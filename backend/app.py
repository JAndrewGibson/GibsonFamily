import os
import threading
import time
from pathlib import Path
from flask import Flask, g, jsonify, request, send_from_directory
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
from backend.config import Config
from backend.database import bump_state_version, get_db, init_db
from backend.security import SESSION_COOKIE_NAME, load_current_session
from backend.modules.auth_webauthn import auth_bp
from backend.modules.finance import finance_bp
from backend.modules.requests_and_plans import requests_bp
from backend.modules.couples_hub import hub_bp
from backend.modules.jewel_trader import jewel_trader_bp
from backend.modules.recap import recap_bp

FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"

PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/setup-status",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/webauthn/authenticate/options",
    "/api/auth/webauthn/authenticate/verify",
    "/api/finance/plaid/webhook",
}

LOCKED_ALLOWED_API_PATHS = PUBLIC_API_PATHS | {
    "/api/auth/unlock-password",
    "/api/auth/lock",
}


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(
        __name__,
        static_folder=str(FRONTEND_DIST) if FRONTEND_DIST.exists() else None,
        static_url_path="",
    )
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    if not app.config.get("TESTING"):
        secret = app.config.get("SECRET_KEY")
        if not secret or secret in ("gibson-family-dev-secret-key", "gibson-default-secret"):
            raise RuntimeError("CRITICAL: FLASK_SECRET_KEY must be configured with a cryptographically secure random string.")

    # Mitigate reverse-proxy IP spoofing for rate-limiting and audit logging
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    allowed_origin = app.config.get("WEBAUTHN_ORIGIN", "http://localhost:5173")
    CORS(
        app,
        resources={r"/api/*": {"origins": [allowed_origin, "http://localhost:5173", "http://127.0.0.1:5173"]}},
        supports_credentials=True,
    )

    init_db(app)

    @app.before_request
    def enforce_api_authentication():
        load_current_session()
        path = request.path

        if not path.startswith("/api/"):
            return None

        if request.method == "OPTIONS":
            return None

        if path in PUBLIC_API_PATHS:
            return None

        # Allow initial partner creation only before onboarding is completed
        if path == "/api/auth/partners" and request.method == "POST":
            db = get_db()
            onb = db.execute("SELECT value FROM app_settings WHERE key = 'onboarding_completed'").fetchone()
            p_cnt = db.execute("SELECT COUNT(*) AS cnt FROM partners").fetchone()["cnt"]
            if not (onb and onb["value"] == "1" and p_cnt >= 1):
                return None

        if not getattr(g, "current_partner", None):
            return jsonify({"error": "Authentication required. Please log in."}), 401

        # CSRF check: For mutating requests authenticated via cookies (no Bearer token)
        if request.method in ("POST", "PUT", "DELETE"):
            auth_header = request.headers.get("Authorization", "")
            if not auth_header.startswith("Bearer "):
                cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
                if cookie_token:
                    csrf_header = (
                        request.headers.get("X-Requested-With")
                        or request.headers.get("X-Gibson-CSRF")
                        or request.headers.get("X-CSRF-Token")
                    )
                    origin = request.headers.get("Origin", "")
                    allowed_origins = {
                        allowed_origin,
                        "http://localhost:5173",
                        "http://127.0.0.1:5173",
                    }
                    if not app.config.get("TESTING") or app.config.get("ENFORCE_CSRF_IN_TESTS"):
                        if not csrf_header and (not origin or origin not in allowed_origins):
                            return jsonify({"error": "CSRF validation failed: missing custom request header or origin mismatch."}), 403

        if getattr(g, "current_session", None) and g.current_session.get("is_screen_locked"):
            if path not in LOCKED_ALLOWED_API_PATHS:
                return jsonify({"error": "Session is screen-locked. Unlock with your Passkey or password."}), 423

        return None

    @app.after_request
    def apply_security_headers(response):
        if (
            request.path.startswith("/api/")
            and request.method in ("POST", "PUT", "DELETE")
            and 200 <= response.status_code < 300
        ):
            try:
                db = get_db()
                bump_state_version(db)
                db.commit()
            except Exception:
                pass

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = (
            "publickey-credentials-get=(self), publickey-credentials-create=(self), camera=(), microphone=(), geolocation=()"
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' https://cdn.plaid.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: https:; "
            "connect-src 'self' https://*.plaid.com; "
            "frame-src 'self' https://cdn.plaid.com https://*.plaid.com https://www.youtube.com https://www.youtube-nocookie.com https://www.instagram.com https://instagram.com; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "frame-ancestors 'none'"
        )
        if request.is_secure or request.headers.get("X-Forwarded-Proto", "") == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        return response

    # Register modular Blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(finance_bp)
    app.register_blueprint(requests_bp)
    app.register_blueprint(hub_bp)
    app.register_blueprint(jewel_trader_bp)
    app.register_blueprint(recap_bp)

    @app.route("/api/health", methods=["GET"])
    def health():
        return jsonify({
            "status": "ok",
            "app": "Family Modular Hub",
        })

    @app.route("/.well-known/apple-app-site-association", methods=["GET"])
    def apple_app_site_association():
        app_id = (app.config.get("APPLE_APP_ID") or "TEAMID.com.gibsonfamily.hub").strip()
        return jsonify({
            "applinks": {
                "apps": [],
                "details": [
                    {
                        "appID": app_id,
                        "paths": ["/*"],
                    }
                ],
            },
            "webcredentials": {
                "apps": [app_id],
            },
        })

    @app.route("/.well-known/assetlinks.json", methods=["GET"])
    def android_asset_links():
        pkg = (app.config.get("ANDROID_PACKAGE_NAME") or "com.gibsonfamily.hub").strip()
        fp = (app.config.get("ANDROID_SHA256_CERT_FINGERPRINT") or "").strip()
        fingerprints = [fp] if fp else []
        return jsonify([
            {
                "relation": [
                    "delegate_permission/common.handle_all_urls",
                    "delegate_permission/common.get_login_creds",
                ],
                "target": {
                    "namespace": "android_app",
                    "package_name": pkg,
                    "sha256_cert_fingerprints": fingerprints,
                },
            }
        ])

    @app.route("/api/account", methods=["DELETE"])
    def account_deletion_root_alias():
        from backend.modules.auth_webauthn import delete_account
        return delete_account()

    def _build_overview_payload(db, actor):
        pending_reqs = db.execute("SELECT COUNT(*) AS cnt FROM purchase_requests WHERE status IN ('pending', 'under_review')").fetchone()["cnt"]
        under_review_reqs = db.execute("SELECT COUNT(*) AS cnt FROM purchase_requests WHERE status = 'under_review'").fetchone()["cnt"]
        planned_reqs = db.execute("SELECT COUNT(*) AS cnt FROM purchase_requests WHERE status = 'budget_planned'").fetchone()["cnt"]
        open_todos = db.execute("SELECT COUNT(*) AS cnt FROM todos WHERE completed = 0").fetchone()["cnt"]
        unchecked_groceries = db.execute("SELECT COUNT(*) AS cnt FROM grocery_items WHERE checked = 0").fetchone()["cnt"]
        active_admin_projects = db.execute("SELECT COUNT(*) AS cnt FROM admin_projects WHERE status = 'active'").fetchone()["cnt"]
        due_recurring_tasks = 0
        try:
            from backend.modules.couples_hub import _hydrate_recurring_task
            rec_rows = db.execute("SELECT * FROM recurring_tasks WHERE is_active = 1").fetchall()
            for r in rec_rows:
                hydrated = _hydrate_recurring_task(db, r)
                if hydrated["is_scheduled_today"] and not (hydrated["today_completion"] and hydrated["today_completion"].get("completed")):
                    due_recurring_tasks += 1
        except Exception:
            pass
        future_goals = db.execute("SELECT COUNT(*) AS cnt FROM future_purchases").fetchone()["cnt"]
        unread_notifs = db.execute(
            "SELECT COUNT(*) AS cnt FROM notifications WHERE recipient_partner_id = ? AND is_read = 0",
            (actor["id"],),
        ).fetchone()["cnt"]
        jewel_trader_my_turn = db.execute(
            "SELECT COUNT(*) AS cnt FROM jewel_trader_games WHERE status = 'active' AND current_turn_partner_id = ?",
            (actor["id"],),
        ).fetchone()["cnt"]
        unwatched_recap_clips = db.execute(
            "SELECT COUNT(*) AS cnt FROM recap_clips WHERE watched = 0"
        ).fetchone()["cnt"]
        sv_row = db.execute("SELECT value FROM app_settings WHERE key = 'state_version'").fetchone()
        state_version = int(sv_row["value"]) if sv_row and str(sv_row["value"]).isdigit() else 1
        return {
            "state_version": state_version,
            "pending_requests": pending_reqs,
            "under_review_requests": under_review_reqs,
            "planned_requests": planned_reqs,
            "open_todos": open_todos,
            "unchecked_groceries": unchecked_groceries,
            "active_admin_projects": active_admin_projects,
            "due_recurring_tasks": due_recurring_tasks,
            "future_goals": future_goals,
            "unread_notifications": unread_notifs,
            "jewel_trader_my_turn": jewel_trader_my_turn,
            "unwatched_recap_clips": unwatched_recap_clips,
        }

    @app.route("/api/overview", methods=["GET"])
    def overview():
        db = get_db()
        actor = g.current_partner
        return jsonify(_build_overview_payload(db, actor))

    @app.route("/api/sync-pulse", methods=["GET"])
    def sync_pulse():
        db = get_db()
        actor = g.current_partner
        return jsonify(_build_overview_payload(db, actor))

    # Serve compiled React SPA in production (e.g., on Render)
    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def serve_frontend(path: str):
        if path.startswith("api/"):
            return jsonify({"error": "Not found"}), 404
        if FRONTEND_DIST.exists():
            target = FRONTEND_DIST / path
            if path and target.exists() and target.is_file():
                resp = send_from_directory(str(FRONTEND_DIST), path)
                if path.endswith(".html") or path in ("sw.js", "manifest.json"):
                    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                return resp
            index_file = FRONTEND_DIST / "index.html"
            if index_file.exists():
                resp = send_from_directory(str(FRONTEND_DIST), "index.html")
                resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                return resp
        return jsonify({
            "app": "Family Hub API",
            "message": "Frontend dist not built yet. Run `npm run build --prefix frontend`.",
        })

    if not app.config.get("TESTING") and not app.config.get("_RECURRING_THREAD_STARTED"):
        # Avoid starting duplicate scheduler in Werkzeug reloader parent process
        if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
            app.config["_RECURRING_THREAD_STARTED"] = True

            def _recurring_scheduler_loop():
                from backend.modules.couples_hub import check_and_dispatch_recurring_notifications
                while True:
                    time.sleep(60)
                    try:
                        with app.app_context():
                            db = get_db()
                            check_and_dispatch_recurring_notifications(db)
                    except Exception:
                        pass

            t = threading.Thread(target=_recurring_scheduler_loop, daemon=True)
            t.start()

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug_mode = os.environ.get("FLASK_DEBUG", "0").strip().lower() in ("1", "true", "yes")
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
