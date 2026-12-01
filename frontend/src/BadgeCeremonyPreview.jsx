import React, { useEffect, useRef, useState } from 'react';
import { Award, Moon, RotateCcw, Sun, X } from 'lucide-react';

const MOCK_POSITIVE_BADGES = [
  { id: 'saver_rate_15', emoji: '🌱', tier_label: 'Savings Rate • Bronze', title: '15% Steady Saver', subtitle: 'Saved 32.4% of income this month', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 32.4, progress_target: 15, progress_text: '32.4% / 15%' },
  { id: 'saver_rate_25', emoji: '🌿', tier_label: 'Savings Rate • Silver', title: '25% Power Saver', subtitle: 'Saved 32.4% of income this month', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 32.4, progress_target: 25, progress_text: '32.4% / 25%' },
  { id: 'on_budget_1', emoji: '🛡️', tier_label: 'On-Budget Endurance • Bronze', title: 'On Budget I (1 Mo)', subtitle: 'Finished under total monthly budget', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1 mo' },
  { id: 'rollover_streak_1', emoji: '✨', tier_label: 'Rollover Endurance • Bronze', title: 'Rollover Starter (1 Mo)', subtitle: 'Carried forward positive unused rollover', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1 mo' },
  { id: 'green_cashflow_1', emoji: '💵', tier_label: 'Cash Flow Endurance • Bronze', title: 'In the Green I (1 Mo)', subtitle: 'Ended month with positive net cash flow', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1 mo' },
  { id: 'no_spend_3', emoji: '🧘', tier_label: 'Zero-Spend • Bronze', title: '3-Day Calm Streak', subtitle: '3 consecutive no-spend days', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 7, progress_target: 3, progress_text: '7 / 3 days' },
  { id: 'no_spend_5', emoji: '🕯️', tier_label: 'Zero-Spend • Silver', title: '5-Day Zen Streak', subtitle: '5 consecutive no-spend days', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 7, progress_target: 5, progress_text: '7 / 5 days' },
  { id: 'no_spend_7', emoji: '🏔️', tier_label: 'Zero-Spend • Gold', title: '7-Day Monk Mode', subtitle: '7 consecutive no-spend days', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 7, progress_target: 7, progress_text: '7 / 7 days' },
  { id: 'no_spend_total_10', emoji: '📆', tier_label: 'Frugal Days • Bronze', title: '10 Quiet Days', subtitle: '10+ no-spend days in one month', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 14, progress_target: 10, progress_text: '14 / 10 days' },
  { id: 'grocery_win_1', emoji: '🛒', tier_label: 'Pantry Discipline • Bronze', title: 'Pantry Planner I', subtitle: 'Stayed under Groceries budget', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1 mo' },
  { id: 'dining_win_1', emoji: '🍳', tier_label: 'Home Chef • Bronze', title: 'Home Chef I', subtitle: 'Stayed under Dining Out budget', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1 mo' },
  { id: 'all_cats_under_1', emoji: '🎯', tier_label: 'Precision • Bronze', title: 'Clean Sweep I', subtitle: 'Every tracked category finished under limit', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1 mo' },
  { id: 'surplus_500', emoji: '🏦', tier_label: 'Surplus • Bronze', title: '$500+ Monthly Surplus', subtitle: 'Kept $500+ unspent below budget', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 840, progress_target: 500, progress_text: '$840 / $500' },
  { id: 'vault_transfer_1', emoji: '🔐', tier_label: 'Vault Builder • Bronze', title: 'First Vault Sweep', subtitle: 'Transferred surplus into savings vault', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1' },
  { id: 'receipt_splitter', emoji: '🧾', tier_label: 'Bookkeeper • Bronze', title: 'Receipt Surgeon', subtitle: 'Split multi-category receipts accurately', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 3, progress_target: 1, progress_text: '3 / 1' },
  { id: 'record_cashflow', emoji: '📈', tier_label: 'Record Breaker', title: 'Best Net Cashflow Ever', subtitle: 'Set a new all-time monthly cashflow record', unlocked: true, is_shame: false, is_repeatable: true, times_earned: 1 },
  { id: 'record_savings_rate', emoji: '🚀', tier_label: 'Record Breaker', title: 'Highest Savings Rate', subtitle: 'New all-time household savings rate', unlocked: true, is_shame: false, is_repeatable: true, times_earned: 1 },
  { id: 'record_no_spend', emoji: '⚡', tier_label: 'Record Breaker', title: 'Longest No-Spend Streak', subtitle: '7 consecutive no-spend days', unlocked: true, is_shame: false, is_repeatable: true, times_earned: 1 },
  { id: 'first_month_close', emoji: '🥂', tier_label: 'Milestone', title: 'First Month Closed', subtitle: 'Officially closed your first budget month', unlocked: true, is_shame: false, is_repeatable: false, progress_current: 1, progress_target: 1, progress_text: '1 / 1' },
];

const MOCK_SHAME_BADGES = [
  { id: 'shame_over_budget', emoji: '🚨', tier_label: 'Wall of Shame', title: 'Budget Buster', subtitle: 'Total spending exceeded monthly limit', unlocked: true, is_shame: true, is_repeatable: true, times_earned: 1 },
];

const FX_COLORS = ['#fbbf24', '#10b981', '#06b6d4', '#ec4899', '#818cf8', '#f43f5e', '#a855f7', '#ffffff'];
const SHAME_FX_COLORS = ['#ef4444', '#dc2626', '#f97316', '#991b1b', '#fca5a5', '#3b82f6'];
const BALLOON_COLORS = ['#fbbf24', '#10b981', '#06b6d4', '#ec4899', '#818cf8', '#f43f5e', '#a855f7'];
const STREAMER_COLORS = ['#fbbf24', '#10b981', '#ec4899', '#06b6d4', '#a855f7', '#f43f5e'];

function RecapCelebrationFX({ burstKey, mode = 'positive', level = 1, cardNum = 1 }) {
  const fgCanvasRef = useRef(null);
  const bgCanvasRef = useRef(null);
  const particlesRef = useRef([]);
  const bgParticlesRef = useRef([]);
  const rafRef = useRef(null);

  useEffect(() => {
    if (!burstKey) return;
    const fgCanvas = fgCanvasRef.current;
    const bgCanvas = bgCanvasRef.current;
    if (!fgCanvas || !fgCanvas.parentElement || !bgCanvas) return;
    const fgCtx = fgCanvas.getContext('2d');
    const bgCtx = bgCanvas.getContext('2d');

    const resize = () => {
      if (!fgCanvas.parentElement) return;
      const rect = fgCanvas.parentElement.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      [fgCanvas, bgCanvas].forEach((c) => {
        c.width = rect.width * dpr;
        c.height = rect.height * dpr;
      });
      fgCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
      bgCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    window.addEventListener('resize', resize);

    const isShame = mode === 'shame';
    const palette = isShame ? SHAME_FX_COLORS : FX_COLORS;
    const lvl = Math.max(1, Math.min(5, level));

    const spawnFireworkBurst = (x, y, color, countOverride) => {
      const count = countOverride || (isShame ? 22 + lvl * 4 : 26 + lvl * 8);
      for (let i = 0; i < count; i++) {
        const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.22;
        const speed = 2.1 + Math.random() * (3.2 + lvl * 0.45);
        particlesRef.current.push({
          kind: 'spark',
          x,
          y,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          gravity: isShame ? 0.085 : 0.06,
          drag: 0.965,
          alpha: 1,
          decay: 0.012 + Math.random() * 0.008,
          size: 2.0 + Math.random() * 2.2,
          color: Math.random() > 0.25 ? color : (isShame ? '#fca5a5' : '#ffffff'),
          trail: [],
        });
      }
    };

    const spawnSparklerFountain = (x, y, count = 24) => {
      for (let i = 0; i < count; i++) {
        const angle = -Math.PI / 2 + (Math.random() - 0.5) * 0.95;
        const speed = 3.2 + Math.random() * 4.5;
        particlesRef.current.push({
          kind: 'spark',
          x,
          y,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          gravity: 0.14,
          drag: 0.97,
          alpha: 1,
          decay: 0.016 + Math.random() * 0.01,
          size: 1.8 + Math.random() * 1.8,
          color: Math.random() > 0.35 ? '#fde68a' : '#fbbf24',
          trail: [],
        });
      }
    };

    const spawnStreamer = (w) => {
      const count = 4 + lvl * 2;
      for (let i = 0; i < count; i++) {
        particlesRef.current.push({
          kind: 'streamer',
          x: Math.random() * w,
          y: -15 - Math.random() * 40,
          vx: (Math.random() - 0.5) * 1.8,
          vy: 1.8 + Math.random() * 2.2,
          amp: 8 + Math.random() * 10,
          freq: 0.08 + Math.random() * 0.06,
          phase: Math.random() * Math.PI * 2,
          len: 26 + Math.random() * 20,
          color: STREAMER_COLORS[Math.floor(Math.random() * STREAMER_COLORS.length)],
          alpha: 0.95,
          decay: 0.004,
        });
      }
    };

    const spawnBalloon = (w, h) => {
      const count = 2 + lvl;
      for (let i = 0; i < count; i++) {
        const r = 13 + Math.random() * 7;
        bgParticlesRef.current.push({
          kind: 'balloon',
          x: 24 + Math.random() * (w - 48),
          y: h + 30 + Math.random() * 50,
          vx: (Math.random() - 0.5) * 0.7,
          vy: -(1.3 + Math.random() * 1.1),
          sway: Math.random() * Math.PI * 2,
          swaySpeed: 0.04 + Math.random() * 0.03,
          r,
          color: BALLOON_COLORS[Math.floor(Math.random() * BALLOON_COLORS.length)],
        });
      }
    };

    const spawnConfettiShower = (w, h) => {
      const total = isShame ? 20 + lvl * 4 : 30 + lvl * 12;
      for (let i = 0; i < total; i++) {
        const fromCenter = i < total / 2;
        particlesRef.current.push({
          kind: 'confetti',
          x: fromCenter ? w * 0.5 + (Math.random() - 0.5) * 40 : Math.random() * w,
          y: fromCenter ? h * 0.3 : -10 - Math.random() * 40,
          vx: fromCenter ? (Math.random() - 0.5) * (5.5 + lvl * 0.6) : (Math.random() - 0.5) * 1.4,
          vy: fromCenter ? -2.2 - Math.random() * 4.0 : 1.3 + Math.random() * 2.2,
          gravity: isShame ? 0.095 : 0.072,
          drag: 0.985,
          w: 6 + Math.random() * 5,
          h: 4 + Math.random() * 4,
          rot: Math.random() * Math.PI * 2,
          vRot: (Math.random() - 0.5) * 0.22,
          wobble: Math.random() * Math.PI * 2,
          wobbleSpeed: 0.08 + Math.random() * 0.07,
          alpha: 1,
          decay: 0.005,
          color: palette[i % palette.length],
        });
      }
    };

    const loop = () => {
      if (!fgCanvas.parentElement) return;
      const rect = fgCanvas.parentElement.getBoundingClientRect();
      fgCtx.clearRect(0, 0, rect.width, rect.height);
      bgCtx.clearRect(0, 0, rect.width, rect.height);

      const bgList = bgParticlesRef.current;
      for (let i = bgList.length - 1; i >= 0; i--) {
        const b = bgList[i];
        b.sway += b.swaySpeed;
        b.x += b.vx + Math.sin(b.sway) * 0.55;
        b.y += b.vy;
        if (b.y < -60) {
          bgList.splice(i, 1);
          continue;
        }
        bgCtx.save();
        bgCtx.globalAlpha = 1;
        bgCtx.beginPath();
        bgCtx.ellipse(b.x, b.y, b.r * 0.85, b.r, 0, 0, Math.PI * 2);
        bgCtx.fillStyle = b.color;
        bgCtx.fill();
        bgCtx.beginPath();
        bgCtx.ellipse(b.x - b.r * 0.28, b.y - b.r * 0.35, b.r * 0.18, b.r * 0.28, -0.3, 0, Math.PI * 2);
        bgCtx.fillStyle = 'rgba(255,255,255,0.45)';
        bgCtx.fill();
        bgCtx.beginPath();
        bgCtx.moveTo(b.x, b.y + b.r);
        bgCtx.quadraticCurveTo(b.x + Math.sin(b.sway) * 6, b.y + b.r + 14, b.x, b.y + b.r + 28);
        bgCtx.strokeStyle = 'rgba(255,255,255,0.75)';
        bgCtx.lineWidth = 1.3;
        bgCtx.stroke();
        bgCtx.restore();
      }

      const list = particlesRef.current;
      for (let i = list.length - 1; i >= 0; i--) {
        const p = list[i];
        if (p.kind === 'streamer') {
          p.phase += p.freq;
          p.x += p.vx + Math.sin(p.phase) * 0.8;
          p.y += p.vy;
          p.alpha -= p.decay;
          if (p.alpha <= 0 || p.y > rect.height + 40) {
            list.splice(i, 1);
            continue;
          }
          fgCtx.save();
          fgCtx.globalAlpha = Math.max(0, p.alpha);
          fgCtx.strokeStyle = p.color;
          fgCtx.lineWidth = 3.2;
          fgCtx.lineCap = 'round';
          fgCtx.beginPath();
          fgCtx.moveTo(p.x, p.y);
          for (let s = 4; s <= p.len; s += 4) {
            fgCtx.lineTo(p.x + Math.sin(p.phase + s * 0.18) * p.amp * 0.5, p.y - s);
          }
          fgCtx.stroke();
          fgCtx.restore();
          continue;
        }

        p.vx *= p.drag;
        p.vy = p.vy * p.drag + p.gravity;
        p.x += p.vx;
        p.y += p.vy;
        p.alpha -= p.decay;

        if (p.alpha <= 0 || p.y > rect.height + 35) {
          list.splice(i, 1);
          continue;
        }

        if (p.kind === 'spark') {
          p.trail.push({ x: p.x, y: p.y });
          if (p.trail.length > 5) p.trail.shift();

          fgCtx.save();
          fgCtx.globalAlpha = Math.max(0, p.alpha);
          if (p.trail.length > 1) {
            fgCtx.beginPath();
            fgCtx.moveTo(p.trail[0].x, p.trail[0].y);
            for (let t = 1; t < p.trail.length; t++) fgCtx.lineTo(p.trail[t].x, p.trail[t].y);
            fgCtx.strokeStyle = p.color;
            fgCtx.lineWidth = p.size * 0.85;
            fgCtx.lineCap = 'round';
            fgCtx.stroke();
          }
          fgCtx.beginPath();
          fgCtx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
          fgCtx.fillStyle = p.color;
          fgCtx.shadowColor = p.color;
          fgCtx.shadowBlur = 10;
          fgCtx.fill();
          fgCtx.restore();
        } else {
          p.rot += p.vRot;
          p.wobble += p.wobbleSpeed;
          const scaleX = Math.cos(p.wobble);

          fgCtx.save();
          fgCtx.translate(p.x, p.y);
          fgCtx.rotate(p.rot);
          fgCtx.scale(scaleX, 1);
          fgCtx.globalAlpha = Math.max(0, p.alpha);
          fgCtx.fillStyle = p.color;
          fgCtx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
          fgCtx.restore();
        }
      }

      if (list.length > 0 || bgList.length > 0) {
        rafRef.current = requestAnimationFrame(loop);
      } else {
        rafRef.current = null;
      }
    };

    const ensureLoop = () => {
      if (!rafRef.current) rafRef.current = requestAnimationFrame(loop);
    };

    const rect = fgCanvas.parentElement.getBoundingClientRect();
    const w = rect.width;
    const h = rect.height;

    const timers = [];
    timers.push(
      setTimeout(() => {
        if (isShame || cardNum >= 2) spawnConfettiShower(w, h);
        spawnFireworkBurst(w * 0.22, h * 0.24, isShame ? '#ef4444' : '#fbbf24');
        spawnFireworkBurst(w * 0.78, h * 0.26, isShame ? '#f97316' : '#ec4899');
        if (!isShame && cardNum >= 3) spawnStreamer(w);
        if (!isShame && lvl >= 3) spawnBalloon(w, h);
        if (!isShame && lvl >= 4) {
          spawnSparklerFountain(w * 0.14, h * 0.55, 18 + lvl * 3);
          spawnSparklerFountain(w * 0.86, h * 0.55, 18 + lvl * 3);
        }
        ensureLoop();
      }, 360)
    );

    timers.push(
      setTimeout(() => {
        spawnFireworkBurst(w * 0.5, h * 0.18, isShame ? '#dc2626' : '#06b6d4');
        ensureLoop();
      }, 720)
    );

    timers.push(
      setTimeout(() => {
        spawnFireworkBurst(w * 0.28, h * 0.36, isShame ? '#ef4444' : '#10b981');
        spawnFireworkBurst(w * 0.72, h * 0.36, isShame ? '#3b82f6' : '#a855f7');
        if (!isShame && lvl >= 5) {
          spawnFireworkBurst(w * 0.5, h * 0.28, '#fbbf24', 44);
          spawnBalloon(w, h);
        }
        ensureLoop();
      }, 1050)
    );

    return () => {
      timers.forEach((t) => clearTimeout(t));
      window.removeEventListener('resize', resize);
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [burstKey, mode, level]);

  return (
    <>
      <canvas
        ref={bgCanvasRef}
        aria-hidden="true"
        style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 5 }}
      />
      <canvas
        ref={fgCanvasRef}
        aria-hidden="true"
        style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 42 }}
      />
    </>
  );
}

function ShameBackdropOverlay({ level, isFadingOut }) {
  if (level <= 0) return null;
  const clamped = Math.min(5, level);
  const oozeScale = clamped === 3 ? 0.45 : clamped === 4 ? 0.9 : clamped >= 5 ? 1.45 : 0;

  return (
    <div className={`month-recap-overlay-layer ${isFadingOut ? 'is-fading-out' : ''}`} aria-hidden="true">
      <div className="shame-siren-overlay" />
      {clamped >= 3 && (
        <svg className="shame-blood-overlay" viewBox="0 0 100 100" preserveAspectRatio="none">
          <defs>
            <linearGradient id="bloodGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#991b1b" />
              <stop offset="70%" stopColor="#7f1d1d" />
              <stop offset="100%" stopColor="#450a0a" />
            </linearGradient>
          </defs>
          <g className="shame-blood-ooze-group" style={{ transform: `scaleY(${oozeScale})` }}>
            <path
              fill="url(#bloodGrad)"
              d="M0 0 H100 V14 C94 14 92 48 88 48 C84 48 82 18 76 18 C70 18 68 62 63 62 C58 62 56 20 50 20 C44 20 42 54 36 54 C31 54 29 17 22 17 C16 17 14 44 9 44 C5 44 3 16 0 16 Z"
            />
          </g>
        </svg>
      )}
      <svg className="shame-crack-overlay" viewBox="0 0 540 660" preserveAspectRatio="none">
        {clamped >= 1 && (
          <g stroke="rgba(254, 202, 202, 0.72)" strokeWidth="2.1" fill="none" strokeLinecap="round">
            <path d="M270 0 L254 62 L280 120 L246 185" />
            <path d="M254 62 L205 92 L175 130" />
          </g>
        )}
        {clamped >= 2 && (
          <g stroke="rgba(254, 202, 202, 0.78)" strokeWidth="2" fill="none" strokeLinecap="round">
            <path d="M0 180 L65 210 L118 258 L185 245 L220 295" />
            <path d="M540 160 L470 198 L420 245 L350 232" />
            <path d="M280 120 L335 152 L390 142" />
          </g>
        )}
        {clamped >= 3 && (
          <g stroke="rgba(254, 202, 202, 0.85)" strokeWidth="2.2" fill="none" strokeLinecap="round">
            <path d="M246 185 L270 265 L235 340 L278 415 L252 485" />
            <path d="M270 265 L345 292 L410 355" />
            <path d="M235 340 L165 375 L105 430" />
          </g>
        )}
        {clamped >= 4 && (
          <g stroke="rgba(255, 255, 255, 0.85)" strokeWidth="1.9" fill="none" strokeLinecap="round">
            <path d="M0 440 L85 415 L155 470 L215 445" />
            <path d="M540 420 L455 450 L385 495 L320 470" />
            <path d="M278 415 L335 510 L310 595 L345 660" />
          </g>
        )}
        {clamped >= 5 && (
          <g stroke="rgba(255, 255, 255, 0.92)" strokeWidth="2.3" fill="none" strokeLinecap="round">
            <path d="M120 0 L145 95 L98 165 L140 235" />
            <path d="M420 0 L395 85 L445 155 L402 225" />
            <path d="M252 485 L195 570 L225 660" />
            <path d="M90 660 L145 560 L210 545" />
            <path d="M460 660 L400 575 L345 555" />
          </g>
        )}
      </svg>
    </div>
  );
}

const POSITIVE_SPARKLE_POINTS = [
  { top: '12%', left: '10%', delay: '0s' },
  { top: '18%', right: '12%', delay: '0.4s' },
  { top: '42%', left: '7%', delay: '0.8s' },
  { top: '48%', right: '8%', delay: '0.2s' },
  { top: '72%', left: '12%', delay: '0.6s' },
  { top: '78%', right: '14%', delay: '1.0s' },
  { top: '28%', left: '22%', delay: '0.3s' },
  { top: '64%', right: '22%', delay: '0.9s' },
];

function PositiveBackdropOverlay({ level, isFadingOut }) {
  if (level < 2) return null;
  const clamped = Math.min(5, level);
  const starCount = clamped >= 5 ? 8 : clamped >= 4 ? 5 : clamped >= 3 ? 3 : 0;

  return (
    <div className={`month-recap-overlay-layer ${isFadingOut ? 'is-fading-out' : ''}`} aria-hidden="true">
      <div className={`positive-aura-overlay level-${clamped}`} />
      {POSITIVE_SPARKLE_POINTS.slice(0, starCount).map((pt, idx) => (
        <span
          key={idx}
          className="positive-star-sparkle"
          style={{ top: pt.top, left: pt.left, right: pt.right, animationDelay: pt.delay }}
        >
          ✦
        </span>
      ))}
    </div>
  );
}

let _cachedFlameSprite = null;
function getFlameSprite() {
  if (_cachedFlameSprite) return _cachedFlameSprite;
  const c = document.createElement('canvas');
  c.width = 64;
  c.height = 64;
  const gctx = c.getContext('2d');
  const grad = gctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0, 'rgba(254, 249, 195, 0.45)');
  grad.addColorStop(0.35, 'rgba(251, 146, 60, 0.36)');
  grad.addColorStop(0.7, 'rgba(220, 38, 38, 0.18)');
  grad.addColorStop(1, 'rgba(220, 38, 38, 0)');
  gctx.fillStyle = grad;
  gctx.fillRect(0, 0, 64, 64);
  _cachedFlameSprite = c;
  return c;
}

function BottomFireCanvas() {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !canvas.parentElement) return;
    const ctx = canvas.getContext('2d');
    const flameSprite = getFlameSprite();
    let rafId = null;

    const resize = () => {
      if (!canvas.parentElement) return;
      const rect = canvas.parentElement.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas.width = rect.width * dpr;
      canvas.height = rect.height * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    window.addEventListener('resize', resize);

    const flames = [];
    const embers = [];

    const spawnFlame = (w, h) => {
      const x = Math.random() * w;
      const life = 0.7 + Math.random() * 0.65;
      flames.push({
        x,
        y: h + 8,
        vx: (Math.random() - 0.5) * 0.8,
        vy: -(1.2 + Math.random() * 1.9),
        r: 18 + Math.random() * 26,
        life,
        maxLife: life,
        wobble: Math.random() * Math.PI * 2,
        wobbleSpeed: 0.08 + Math.random() * 0.08,
      });
    };

    const spawnEmber = (w, h) => {
      embers.push({
        x: Math.random() * w,
        y: h - 4,
        vx: (Math.random() - 0.5) * 1.3,
        vy: -(1.6 + Math.random() * 2.4),
        size: 1.2 + Math.random() * 1.8,
        alpha: 0.95,
        decay: 0.014 + Math.random() * 0.014,
        wobble: Math.random() * Math.PI * 2,
      });
    };

    const tick = () => {
      if (!canvas.parentElement) return;
      const rect = canvas.parentElement.getBoundingClientRect();
      const w = rect.width;
      const h = rect.height;

      ctx.clearRect(0, 0, w, h);

      const baseGrad = ctx.createLinearGradient(0, h, 0, h - 90);
      baseGrad.addColorStop(0, 'rgba(234, 88, 12, 0.36)');
      baseGrad.addColorStop(0.55, 'rgba(220, 38, 38, 0.14)');
      baseGrad.addColorStop(1, 'rgba(220, 38, 38, 0)');
      ctx.fillStyle = baseGrad;
      ctx.fillRect(0, h - 90, w, 90);

      for (let i = 0; i < 3; i++) spawnFlame(w, h);
      if (Math.random() < 0.6) spawnEmber(w, h);

      ctx.save();
      ctx.globalCompositeOperation = 'lighter';

      for (let i = flames.length - 1; i >= 0; i--) {
        const f = flames[i];
        f.wobble += f.wobbleSpeed;
        f.x += f.vx + Math.sin(f.wobble) * 0.65;
        f.y += f.vy;
        f.life -= 0.024;
        if (f.life <= 0) {
          flames.splice(i, 1);
          continue;
        }
        const t = f.life / f.maxLife;
        const radius = f.r * (0.45 + 0.55 * t);
        ctx.globalAlpha = t;
        ctx.drawImage(flameSprite, f.x - radius, f.y - radius, radius * 2, radius * 2);
      }

      ctx.globalAlpha = 1;
      for (let i = embers.length - 1; i >= 0; i--) {
        const e = embers[i];
        e.wobble += 0.12;
        e.x += e.vx + Math.sin(e.wobble) * 0.55;
        e.y += e.vy;
        e.alpha -= e.decay;
        if (e.alpha <= 0 || e.y < 0) {
          embers.splice(i, 1);
          continue;
        }
        ctx.fillStyle = `rgba(253, 224, 71, ${e.alpha})`;
        ctx.fillRect(e.x - e.size, e.y - e.size, e.size * 2, e.size * 2);
      }

      ctx.restore();
      rafId = requestAnimationFrame(tick);
    };

    rafId = requestAnimationFrame(tick);
    return () => {
      window.removeEventListener('resize', resize);
      if (rafId) cancelAnimationFrame(rafId);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 1 }}
    />
  );
}

function FullBorderFireCanvas() {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !canvas.parentElement) return;
    const ctx = canvas.getContext('2d');
    const flameSprite = getFlameSprite();
    let rafId = null;

    const resize = () => {
      if (!canvas.parentElement) return;
      const rect = canvas.parentElement.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas.width = rect.width * dpr;
      canvas.height = rect.height * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    window.addEventListener('resize', resize);

    const flames = [];
    const embers = [];

    const spawnEdgeFlame = (w, h) => {
      const edge = Math.random();
      let x, y, vx, vy;
      if (edge < 0.36) {
        // Bottom edge
        x = Math.random() * w;
        y = h + 6;
        vx = (Math.random() - 0.5) * 0.9;
        vy = -(1.4 + Math.random() * 2.0);
      } else if (edge < 0.62) {
        // Left edge
        x = -4;
        y = Math.random() * h;
        vx = 0.8 + Math.random() * 1.4;
        vy = -(0.8 + Math.random() * 1.4);
      } else if (edge < 0.88) {
        // Right edge
        x = w + 4;
        y = Math.random() * h;
        vx = -(0.8 + Math.random() * 1.4);
        vy = -(0.8 + Math.random() * 1.4);
      } else {
        // Top edge
        x = Math.random() * w;
        y = -4;
        vx = (Math.random() - 0.5) * 0.9;
        vy = 0.7 + Math.random() * 1.3;
      }
      const life = 0.65 + Math.random() * 0.55;
      flames.push({
        x,
        y,
        vx,
        vy,
        r: 18 + Math.random() * 24,
        life,
        maxLife: life,
        wobble: Math.random() * Math.PI * 2,
        wobbleSpeed: 0.09 + Math.random() * 0.08,
      });
    };

    const spawnEdgeEmber = (w, h) => {
      const side = Math.random();
      let x, y, vx, vy;
      if (side < 0.4) {
        x = Math.random() * w;
        y = h - 4;
        vx = (Math.random() - 0.5) * 1.5;
        vy = -(1.8 + Math.random() * 2.5);
      } else if (side < 0.7) {
        x = 4;
        y = Math.random() * h;
        vx = 1.0 + Math.random() * 1.6;
        vy = -(1.0 + Math.random() * 1.8);
      } else {
        x = w - 4;
        y = Math.random() * h;
        vx = -(1.0 + Math.random() * 1.6);
        vy = -(1.0 + Math.random() * 1.8);
      }
      embers.push({
        x,
        y,
        vx,
        vy,
        size: 1.2 + Math.random() * 2.0,
        alpha: 0.95,
        decay: 0.015 + Math.random() * 0.015,
        wobble: Math.random() * Math.PI * 2,
      });
    };

    const tick = () => {
      if (!canvas.parentElement) return;
      const rect = canvas.parentElement.getBoundingClientRect();
      const w = rect.width;
      const h = rect.height;

      ctx.clearRect(0, 0, w, h);

      for (let i = 0; i < 6; i++) spawnEdgeFlame(w, h);
      if (Math.random() < 0.75) spawnEdgeEmber(w, h);

      ctx.save();
      ctx.globalCompositeOperation = 'lighter';

      for (let i = flames.length - 1; i >= 0; i--) {
        const f = flames[i];
        f.wobble += f.wobbleSpeed;
        f.x += f.vx + Math.sin(f.wobble) * 0.55;
        f.y += f.vy;
        f.life -= 0.027;
        if (f.life <= 0) {
          flames.splice(i, 1);
          continue;
        }
        const t = f.life / f.maxLife;
        const radius = f.r * (0.45 + 0.55 * t);
        ctx.globalAlpha = t;
        ctx.drawImage(flameSprite, f.x - radius, f.y - radius, radius * 2, radius * 2);
      }

      ctx.globalAlpha = 1;
      for (let i = embers.length - 1; i >= 0; i--) {
        const e = embers[i];
        e.wobble += 0.12;
        e.x += e.vx + Math.sin(e.wobble) * 0.5;
        e.y += e.vy;
        e.alpha -= e.decay;
        if (e.alpha <= 0 || e.y < -10 || e.x < -10 || e.x > w + 10) {
          embers.splice(i, 1);
          continue;
        }
        ctx.fillStyle = `rgba(253, 224, 71, ${e.alpha})`;
        ctx.fillRect(e.x - e.size, e.y - e.size, e.size * 2, e.size * 2);
      }

      ctx.restore();
      rafId = requestAnimationFrame(tick);
    };

    rafId = requestAnimationFrame(tick);
    return () => {
      window.removeEventListener('resize', resize);
      if (rafId) cancelAnimationFrame(rafId);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 43 }}
    />
  );
}

function FullScreenFireworksCanvas({ active }) {
  const canvasRef = useRef(null);
  const sparksRef = useRef([]);
  const rafRef = useRef(null);

  useEffect(() => {
    if (!active) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas.width = window.innerWidth * dpr;
      canvas.height = window.innerHeight * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    window.addEventListener('resize', resize);

    const spawnBurst = () => {
      if (sparksRef.current.length > 220) return;
      const w = window.innerWidth;
      const h = window.innerHeight;
      const cx = w * (0.08 + Math.random() * 0.84);
      const cy = h * (0.08 + Math.random() * 0.68);
      const color = FX_COLORS[Math.floor(Math.random() * FX_COLORS.length)];
      const count = 26 + Math.floor(Math.random() * 14);
      for (let i = 0; i < count; i++) {
        const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.2;
        const speed = 2.4 + Math.random() * 5.2;
        sparksRef.current.push({
          x: cx,
          y: cy,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          gravity: 0.065,
          drag: 0.965,
          alpha: 1,
          decay: 0.011 + Math.random() * 0.008,
          size: 2.0 + Math.random() * 2.4,
          color: Math.random() > 0.22 ? color : '#ffffff',
          trail: [],
        });
      }
    };

    const loop = () => {
      const w = window.innerWidth;
      const h = window.innerHeight;
      ctx.clearRect(0, 0, w, h);

      const list = sparksRef.current;
      for (let i = list.length - 1; i >= 0; i--) {
        const p = list[i];
        p.vx *= p.drag;
        p.vy = p.vy * p.drag + p.gravity;
        p.x += p.vx;
        p.y += p.vy;
        p.alpha -= p.decay;
        if (p.alpha <= 0 || p.y > h + 30) {
          list.splice(i, 1);
          continue;
        }
        p.trail.push({ x: p.x, y: p.y });
        if (p.trail.length > 6) p.trail.shift();

        ctx.globalAlpha = Math.max(0, p.alpha);
        if (p.trail.length > 1) {
          ctx.beginPath();
          ctx.moveTo(p.trail[0].x, p.trail[0].y);
          for (let t = 1; t < p.trail.length; t++) ctx.lineTo(p.trail[t].x, p.trail[t].y);
          ctx.strokeStyle = p.color;
          ctx.lineWidth = p.size * 0.85;
          ctx.lineCap = 'round';
          ctx.stroke();
        }
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;

      rafRef.current = requestAnimationFrame(loop);
    };

    // Initial salvo + continuous bursts across the screen
    spawnBurst();
    spawnBurst();
    const interval = setInterval(() => {
      spawnBurst();
      if (Math.random() > 0.45) spawnBurst();
    }, 480);

    rafRef.current = requestAnimationFrame(loop);
    return () => {
      clearInterval(interval);
      window.removeEventListener('resize', resize);
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      sparksRef.current = [];
    };
  }, [active]);

  if (!active) return null;
  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{
        position: 'fixed',
        inset: 0,
        width: '100vw',
        height: '100vh',
        pointerEvents: 'none',
        zIndex: 3,
      }}
    />
  );
}

function FullScreenRainCanvas({ active, includeConfetti, includeGoldBars }) {
  const canvasRef = useRef(null);
  const itemsRef = useRef([]);
  const rafRef = useRef(null);
  const flagsRef = useRef({ includeConfetti, includeGoldBars });

  useEffect(() => {
    flagsRef.current = { includeConfetti, includeGoldBars };
  }, [includeConfetti, includeGoldBars]);

  useEffect(() => {
    if (!active) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas.width = window.innerWidth * dpr;
      canvas.height = window.innerHeight * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    window.addEventListener('resize', resize);

    // Pre-render diamond and gold bar sprites once for 60fps drawImage blitting
    const diamondSprite = document.createElement('canvas');
    diamondSprite.width = 48;
    diamondSprite.height = 48;
    const dctx = diamondSprite.getContext('2d');
    dctx.font = '34px sans-serif';
    dctx.textAlign = 'center';
    dctx.textBaseline = 'middle';
    dctx.fillText('💎', 24, 24);

    const moneySprite = document.createElement('canvas');
    moneySprite.width = 48;
    moneySprite.height = 48;
    const mctx = moneySprite.getContext('2d');
    mctx.font = '900 34px Inter, sans-serif';
    mctx.textAlign = 'center';
    mctx.textBaseline = 'middle';
    const mgrad = mctx.createLinearGradient(10, 6, 38, 42);
    mgrad.addColorStop(0, '#bbf7d0');
    mgrad.addColorStop(0.5, '#22c55e');
    mgrad.addColorStop(1, '#15803d');
    mctx.lineWidth = 4;
    mctx.strokeStyle = 'rgba(6, 78, 59, 0.85)';
    mctx.strokeText('$', 24, 25);
    mctx.fillStyle = mgrad;
    mctx.fillText('$', 24, 25);

    const spawnItem = (w) => {
      const { includeConfetti: hasConfetti, includeGoldBars: hasGold } = flagsRef.current;
      const roll = Math.random();
      let kind = 'diamond';
      if (hasGold && roll < 0.36) {
        kind = 'gold';
      } else if (hasConfetti && roll < (hasGold ? 0.68 : 0.45)) {
        kind = 'confetti';
      }

      if (kind === 'confetti') {
        itemsRef.current.push({
          kind: 'confetti',
          x: Math.random() * w,
          y: -16,
          vx: (Math.random() - 0.5) * 1.4,
          vy: 2.4 + Math.random() * 2.5,
          w: 8 + Math.random() * 4,
          h: 5 + Math.random() * 4,
          rot: Math.random() * Math.PI * 2,
          vRot: (Math.random() - 0.5) * 0.14,
          wobble: Math.random() * Math.PI * 2,
          color: FX_COLORS[Math.floor(Math.random() * FX_COLORS.length)],
        });
      } else if (kind === 'gold') {
        itemsRef.current.push({
          kind: 'gold',
          x: Math.random() * w,
          y: -24,
          vx: (Math.random() - 0.5) * 0.9,
          vy: 2.9 + Math.random() * 2.4,
          size: 30 + Math.random() * 14,
          rot: (Math.random() - 0.5) * 0.6,
          vRot: (Math.random() - 0.5) * 0.04,
        });
      } else {
        itemsRef.current.push({
          kind: 'diamond',
          x: Math.random() * w,
          y: -26,
          vx: (Math.random() - 0.5) * 0.8,
          vy: 2.6 + Math.random() * 2.5,
          size: 26 + Math.random() * 12,
          rot: (Math.random() - 0.5) * 0.4,
          vRot: (Math.random() - 0.5) * 0.03,
        });
      }
    };

    const loop = () => {
      const w = window.innerWidth;
      const h = window.innerHeight;
      ctx.clearRect(0, 0, w, h);

      if (itemsRef.current.length < 72) {
        spawnItem(w);
      }

      const list = itemsRef.current;
      for (let i = list.length - 1; i >= 0; i--) {
        const p = list[i];
        p.x += p.vx;
        p.y += p.vy;
        p.rot += p.vRot;
        if (p.y > h + 40) {
          list.splice(i, 1);
          continue;
        }
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        if (p.kind === 'confetti') {
          p.wobble += 0.09;
          ctx.scale(Math.cos(p.wobble), 1);
          ctx.fillStyle = p.color;
          ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
        } else if (p.kind === 'gold') {
          ctx.drawImage(moneySprite, -p.size / 2, -p.size / 2, p.size, p.size);
        } else {
          ctx.drawImage(diamondSprite, -p.size / 2, -p.size / 2, p.size, p.size);
        }
        ctx.restore();
      }

      rafRef.current = requestAnimationFrame(loop);
    };

    rafRef.current = requestAnimationFrame(loop);
    return () => {
      window.removeEventListener('resize', resize);
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      itemsRef.current = [];
    };
  }, [active]);

  if (!active) return null;
  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{
        position: 'fixed',
        inset: 0,
        width: '100vw',
        height: '100vh',
        pointerEvents: 'none',
        zIndex: 4,
      }}
    />
  );
}

export default function BadgeCeremonyPreview() {
  const [theme, setTheme] = useState('light');
  const [badgeCount, setBadgeCount] = useState(19);
  const [includeShame, setIncludeShame] = useState(false);

  const [ceremonyPhase, setCeremonyPhase] = useState('dimming'); // 'dimming' | 'intro' | 'slam' | 'collapsing' | 'done'
  const [ceremonyMode, setCeremonyMode] = useState('positive'); // 'positive' | 'shame'
  const [chainShameAfter, setChainShameAfter] = useState(false);
  const [slamIndex, setSlamIndex] = useState(0);
  const [fxBurstKey, setFxBurstKey] = useState(0);
  const [gridSlamCount, setGridSlamCount] = useState(0);

  // Force dark mode during the ceremony; restore user's chosen theme over 2s once done
  useEffect(() => {
    const root = document.documentElement;
    if (ceremonyPhase === 'dimming') {
      root.classList.remove('ceremony-theme-restoring');
      root.classList.remove('ceremony-theme-dimming');
      root.setAttribute('data-theme', 'light');
      const t = setTimeout(() => {
        root.classList.add('ceremony-theme-dimming');
        void root.offsetHeight;
        root.setAttribute('data-theme', 'dark');
      }, 60);
      return () => clearTimeout(t);
    }
    root.classList.remove('ceremony-theme-dimming');
    if (ceremonyPhase === 'done') {
      if (theme !== 'dark') {
        root.classList.add('ceremony-theme-restoring');
        void root.offsetHeight;
        root.setAttribute('data-theme', theme);
        const restoreTimer = setTimeout(() => {
          root.classList.remove('ceremony-theme-restoring');
        }, 2100);
        return () => clearTimeout(restoreTimer);
      }
      root.classList.remove('ceremony-theme-restoring');
      root.setAttribute('data-theme', theme);
    } else {
      root.classList.remove('ceremony-theme-restoring');
      root.setAttribute('data-theme', 'dark');
    }
  }, [ceremonyPhase, theme]);

  const unlockedPositiveList = MOCK_POSITIVE_BADGES.slice(0, badgeCount);
  const unlockedShameList = includeShame ? MOCK_SHAME_BADGES : [];
  const slideEightBadges = [...unlockedPositiveList, ...unlockedShameList];
  const ceremonyList = ceremonyMode === 'shame' ? unlockedShameList : unlockedPositiveList;
  const activeLevel = ceremonyPhase === 'done' || ceremonyPhase === 'intro' || ceremonyPhase === 'dimming' ? 0 : Math.min(5, slamIndex + 1);
  const isFadingOut = ceremonyPhase === 'collapsing';

  const startCeremony = (mode = 'positive', chainShame = includeShame, forceTheme = theme) => {
    const targetList = mode === 'shame' ? unlockedShameList : unlockedPositiveList;
    if (targetList.length === 0) return;
    setCeremonyMode(mode);
    setChainShameAfter(chainShame);
    setSlamIndex(0);
    if (forceTheme === 'light' && mode === 'positive') {
      setCeremonyPhase('dimming');
    } else if (targetList.length > 1) {
      setCeremonyPhase('intro');
    } else {
      setCeremonyPhase('slam');
      setFxBurstKey((k) => k + 1);
    }
  };

  useEffect(() => {
    startCeremony('positive', includeShame, theme);
  }, [badgeCount, includeShame]);

  useEffect(() => {
    if (ceremonyPhase === 'dimming') {
      const dimTimer = setTimeout(() => {
        if (ceremonyList.length > 1) {
          setCeremonyPhase('intro');
        } else {
          setCeremonyPhase('slam');
          setFxBurstKey((k) => k + 1);
        }
      }, 5000);
      return () => clearTimeout(dimTimer);
    }
    if (ceremonyPhase === 'intro') {
      const introTimer = setTimeout(() => {
        setCeremonyPhase('slam');
        setSlamIndex(0);
        setFxBurstKey((k) => k + 1);
      }, 2200);
      return () => clearTimeout(introTimer);
    }
    if (ceremonyPhase === 'slam' && ceremonyList.length > 0) {
      const isFinalCard = slamIndex === ceremonyList.length - 1;
      const durationMs = isFinalCard ? 4600 : slamIndex >= 14 ? 4200 : 2800;
      const stepTimer = setTimeout(() => {
        if (slamIndex < ceremonyList.length - 1) {
          setSlamIndex((prev) => prev + 1);
          setFxBurstKey((k) => k + 1);
        } else {
          setCeremonyPhase('collapsing');
        }
      }, durationMs);
      return () => clearTimeout(stepTimer);
    }
    if (ceremonyPhase === 'collapsing') {
      const collapseTimer = setTimeout(() => {
        if (ceremonyMode === 'positive' && chainShameAfter && unlockedShameList.length > 0) {
          startCeremony('shame', false);
        } else {
          setGridSlamCount(0);
          setCeremonyPhase('done');
          setChainShameAfter(false);
        }
      }, 1500);
      return () => clearTimeout(collapseTimer);
    }
  }, [ceremonyPhase, slamIndex, ceremonyList.length, ceremonyMode, chainShameAfter, unlockedShameList.length]);

  // Rapid-fire slam each badge card onto the final grid one at a time
  useEffect(() => {
    if (ceremonyPhase !== 'done') {
      setGridSlamCount(0);
      return;
    }
    if (gridSlamCount >= slideEightBadges.length) return;
    const rapidTimer = setTimeout(() => {
      setGridSlamCount((c) => c + 1);
    }, 75);
    return () => clearTimeout(rapidTimer);
  }, [ceremonyPhase, gridSlamCount, slideEightBadges.length]);

  const isShameCeremonyActive =
    ceremonyMode === 'shame' && (ceremonyPhase === 'intro' || ceremonyPhase === 'slam');
  const isRainbowChampionActive =
    ceremonyMode === 'positive' && ceremonyPhase === 'slam' && slamIndex >= 8;
  const isPositiveChampionActive =
    ceremonyMode === 'positive' && ceremonyPhase === 'slam' && slamIndex >= 3 && !isRainbowChampionActive;
  const isBottomFire =
    (ceremonyPhase === 'slam' || ceremonyPhase === 'collapsing') && ceremonyMode === 'positive' && slamIndex >= 4;
  const isFullBorderFire =
    (ceremonyPhase === 'slam' || ceremonyPhase === 'collapsing') && ceremonyMode === 'positive' && slamIndex >= 15;
  const isFullScreenFireworks =
    ceremonyPhase === 'slam' && ceremonyMode === 'positive' && slamIndex >= 10;
  const isPageSearchlights =
    (ceremonyPhase === 'slam' || ceremonyPhase === 'collapsing') && ceremonyMode === 'positive' && slamIndex >= 6;
  const isDiamondRain =
    (ceremonyPhase === 'slam' || ceremonyPhase === 'collapsing') && ceremonyMode === 'positive' && slamIndex >= 12;
  const isRainConfetti = slamIndex >= 13;
  const isRainGoldBars = slamIndex >= 15;
  const isDoubleSpinCard = ceremonyPhase === 'slam' && slamIndex >= 14;

  // Ramp shake from subtle (1.5px) on card 1 to max (10px) at card 15 (slamIndex === 14)
  const shakeRatio = Math.min(1, slamIndex / 14);
  const shakePx = (1.5 + shakeRatio * 8.5).toFixed(2);
  const shakeDeg = (0.2 + shakeRatio * 1.35).toFixed(2);
  const cardShakeClass =
    ceremonyPhase === 'slam'
      ? slamIndex % 2 === 0
        ? 'recap-card-shake-a'
        : 'recap-card-shake-b'
      : '';

  return (
    <div
      className="preview-root-shell"
      style={{
        minHeight: '100vh',
        backgroundColor: 'var(--bg-body)',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
        gap: '0.85rem',
        transition: ceremonyPhase === 'done' ? 'background-color 0.6s ease, color 0.6s ease' : undefined,
      }}
    >
      <style>{`
        @keyframes comboPopShake {
          0% {
            opacity: 0;
            transform: rotate(-16deg) scale(1.65) translate(0, -6px);
          }
          22% {
            opacity: 1;
            transform: rotate(-6deg) scale(1.22) translate(-4px, 2px);
          }
          42% {
            transform: rotate(-15deg) scale(1.14) translate(4px, -2px);
          }
          62% {
            transform: rotate(-7deg) scale(1.06) translate(-3px, 1px);
          }
          80% {
            transform: rotate(-12deg) scale(1.02) translate(2px, 0);
          }
          100% {
            opacity: 1;
            transform: rotate(-10deg) scale(1) translate(0, 0);
          }
        }
        .badge-combo-counter {
          position: absolute;
          top: -12px;
          left: -10px;
          z-index: 25;
          padding: 0.25rem 0.65rem;
          border-radius: 10px;
          font-size: 1.2rem;
          font-weight: 900;
          font-style: italic;
          letter-spacing: -0.02em;
          line-height: 1.1;
          color: #1e1b4b;
          background: linear-gradient(135deg, #fde047 0%, #f59e0b 65%, #f97316 100%);
          border: 2px solid #fffbeb;
          box-shadow: 0 8px 20px rgba(245, 158, 11, 0.55), 0 0 18px rgba(253, 224, 71, 0.5);
          pointer-events: none;
          user-select: none;
          animation: comboPopShake 0.52s cubic-bezier(0.22, 1, 0.36, 1) forwards;
        }
        .badge-combo-counter.is-shame {
          color: #fff;
          background: linear-gradient(135deg, #ef4444 0%, #b91c1c 100%);
          border-color: #fecaca;
          box-shadow: 0 8px 20px rgba(239, 68, 68, 0.6), 0 0 18px rgba(239, 68, 68, 0.5);
        }
        @keyframes flameFlicker {
          0%, 100% {
            transform: scaleY(1) scaleX(1) translateY(0);
            opacity: 0.9;
          }
          33% {
            transform: scaleY(1.16) scaleX(0.94) translateY(-4px);
            opacity: 1;
          }
          66% {
            transform: scaleY(0.92) scaleX(1.06) translateY(2px);
            opacity: 0.82;
          }
        }
        @keyframes onFireTextPop {
          0% {
            opacity: 0;
            transform: translateY(14px) scale(0.85);
          }
          65% {
            opacity: 1;
            transform: translateY(-2px) scale(1.06);
          }
          100% {
            opacity: 1;
            transform: translateY(0) scale(1);
          }
        }
        @keyframes onFirePulse {
          0%, 100% {
            transform: scale(1);
            filter: drop-shadow(0 0 10px rgba(249, 115, 22, 0.85));
          }
          50% {
            transform: scale(1.04);
            filter: drop-shadow(0 0 18px rgba(251, 191, 36, 0.95));
          }
        }
        .on-fire-bottom-layer {
          position: absolute;
          left: 0;
          right: 0;
          bottom: 0;
          height: 150px;
          pointer-events: none;
          z-index: 22;
          overflow: hidden;
          transition: opacity 0.8s ease-out;
        }
        .on-fire-bottom-layer.is-fading-out {
          opacity: 0;
        }
        .on-fire-text-stack {
          position: absolute;
          left: 0;
          right: 0;
          bottom: 14px;
          display: flex;
          flex-direction: column;
          align-items: center;
          gap: 0.55rem;
          z-index: 2;
        }
        @keyframes badgeCollectorShake {
          0%, 100% {
            transform: translate(0, 0) rotate(0deg) scale(1);
          }
          15% {
            transform: translate(-2px, -1px) rotate(-1.6deg) scale(1.03);
          }
          30% {
            transform: translate(2px, 1px) rotate(1.6deg) scale(1.03);
          }
          45% {
            transform: translate(-2px, 1px) rotate(-1.2deg) scale(1.02);
          }
          60% {
            transform: translate(2px, -1px) rotate(1.4deg) scale(1.04);
          }
          75% {
            transform: translate(-1px, 1px) rotate(-0.8deg) scale(1.02);
          }
          90% {
            transform: translate(1px, -1px) rotate(0.8deg) scale(1.01);
          }
        }
        .badge-collector-label {
          font-size: 1.12rem;
          font-weight: 900;
          letter-spacing: 0.12em;
          text-transform: uppercase;
          background: linear-gradient(180deg, #ffffff 0%, #67e8f9 45%, #38bdf8 100%);
          -webkit-background-clip: text;
          -webkit-text-fill-color: transparent;
          filter: drop-shadow(0 0 12px rgba(56, 189, 248, 0.9));
          animation: onFireTextPop 0.45s cubic-bezier(0.22, 1, 0.36, 1) forwards, badgeCollectorShake 0.42s ease-in-out 0.45s infinite;
        }
        @keyframes rainbowBorderFlow {
          0% {
            background-position: 0% 50%;
          }
          50% {
            background-position: 100% 50%;
          }
          100% {
            background-position: 0% 50%;
          }
        }
        @keyframes rainbowAuraGlow {
          0% {
            box-shadow: 0 0 34px rgba(239, 68, 68, 0.55), 0 0 60px rgba(245, 158, 11, 0.35);
          }
          25% {
            box-shadow: 0 0 34px rgba(16, 185, 129, 0.55), 0 0 60px rgba(6, 182, 212, 0.35);
          }
          50% {
            box-shadow: 0 0 34px rgba(56, 189, 248, 0.55), 0 0 60px rgba(99, 102, 241, 0.35);
          }
          75% {
            box-shadow: 0 0 34px rgba(168, 85, 247, 0.55), 0 0 60px rgba(236, 72, 153, 0.35);
          }
          100% {
            box-shadow: 0 0 34px rgba(239, 68, 68, 0.55), 0 0 60px rgba(245, 158, 11, 0.35);
          }
        }
        .month-recap-container.rainbow-champion-active {
          border-color: transparent !important;
          box-shadow: 0 0 36px rgba(56, 189, 248, 0.45), 0 0 64px rgba(236, 72, 153, 0.35);
        }
        .rainbow-border-ring {
          position: absolute;
          inset: 0;
          padding: 5px;
          border-radius: 24px;
          background: linear-gradient(120deg, #ef4444, #f59e0b, #fde047, #10b981, #06b6d4, #6366f1, #ec4899, #ef4444);
          background-size: 300% 300%;
          animation: rainbowBorderFlow 1.8s linear infinite;
          -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
          -webkit-mask-composite: xor;
          mask-composite: exclude;
          pointer-events: none;
          z-index: 45;
        }
        .rainbow-outer-aura {
          position: absolute;
          inset: -20px;
          border-radius: 40px;
          background: linear-gradient(120deg, #ef4444, #f59e0b, #fde047, #10b981, #06b6d4, #6366f1, #ec4899, #ef4444);
          background-size: 300% 300%;
          animation: rainbowBorderFlow 1.8s linear infinite;
          filter: blur(22px);
          opacity: 0.78;
          pointer-events: none;
          z-index: 0;
        }
        @keyframes doubleSpinSlam {
          0% {
            opacity: 0;
            transform: translateY(-70px) scale(0.5) rotate(0deg);
          }
          55% {
            opacity: 1;
            transform: translateY(-14px) scale(1.38) rotate(720deg);
          }
          78% {
            transform: translateY(4px) scale(0.94) rotate(720deg);
          }
          100% {
            opacity: 1;
            transform: translateY(0) scale(1) rotate(720deg);
          }
        }
        .badge-card-double-spin {
          animation: doubleSpinSlam 1.15s cubic-bezier(0.22, 1, 0.36, 1) forwards !important;
        }
        .recap-card-shake-delayed {
          animation-delay: 0.72s !important;
        }
        html.ceremony-theme-dimming,
        html.ceremony-theme-dimming body,
        html.ceremony-theme-dimming .preview-root-shell,
        html.ceremony-theme-dimming .preview-controls-bar,
        html.ceremony-theme-dimming .month-recap-container,
        html.ceremony-theme-dimming .month-recap-top-header,
        html.ceremony-theme-dimming .badge-slam-stage {
          transition: background-color 4.8s ease, color 4.8s ease, border-color 4.8s ease, box-shadow 4.8s ease !important;
        }
        html.ceremony-theme-restoring,
        html.ceremony-theme-restoring body,
        html.ceremony-theme-restoring .preview-root-shell,
        html.ceremony-theme-restoring .preview-controls-bar,
        html.ceremony-theme-restoring .month-recap-container,
        html.ceremony-theme-restoring .month-recap-top-header,
        html.ceremony-theme-restoring .badge-slam-stage {
          transition: background-color 2s ease, color 2s ease, border-color 2s ease, box-shadow 2s ease !important;
        }
        .badge-ceremony-intro .searchlight-left {
          animation: pageSearchlightLeft 3.2s ease-in-out infinite;
        }
        .badge-ceremony-intro .searchlight-right {
          animation: pageSearchlightRight 3.2s ease-in-out infinite;
        }
        @keyframes badgeGridRapidSlam {
          0% {
            opacity: 0;
            transform: scale(1.28) translateY(-14px);
            box-shadow: 0 0 26px rgba(251, 191, 36, 0.75);
          }
          65% {
            opacity: 1;
            transform: scale(0.96) translateY(2px);
          }
          100% {
            opacity: 1;
            transform: scale(1) translateY(0);
          }
        }
        .badge-grid-rapid-slam {
          animation: badgeGridRapidSlam 0.32s cubic-bezier(0.22, 1, 0.36, 1) forwards;
        }
        .month-recap-container.ceremony-glass-active {
          background-color: rgba(15, 23, 42, 0.72) !important;
          backdrop-filter: blur(10px);
          -webkit-backdrop-filter: blur(10px);
        }
        @media (max-width: 768px) {
          .month-recap-container.ceremony-mobile-floating {
            width: 88vw !important;
            max-width: 88vw !important;
            height: auto !important;
            min-height: 490px !important;
            max-height: 74dvh !important;
            border-radius: 22px !important;
            margin: 0 auto !important;
          }
          .month-recap-container.ceremony-mobile-floating .month-recap-top-header {
            background: linear-gradient(180deg, rgba(15, 23, 42, 0.78) 0%, rgba(15, 23, 42, 0.4) 70%, rgba(15, 23, 42, 0) 100%) !important;
          }
        }
        .on-fire-label {
          text-align: center;
          font-size: 1.25rem;
          font-weight: 900;
          letter-spacing: 0.02em;
          background: linear-gradient(180deg, #fffbeb 0%, #fde047 45%, #fb923c 100%);
          -webkit-background-clip: text;
          -webkit-text-fill-color: transparent;
          animation: onFireTextPop 0.45s cubic-bezier(0.22, 1, 0.36, 1) forwards, onFirePulse 1.4s ease-in-out 0.45s infinite;
        }
        @keyframes cardSlamShakeA {
          0%, 100% { transform: translate(0, 0) rotate(0deg); }
          15% { transform: translate(calc(var(--shake-px, 2px) * -1), calc(var(--shake-px, 2px) * 0.5)) rotate(calc(var(--shake-deg, 0.3deg) * -1)); }
          30% { transform: translate(var(--shake-px, 2px), calc(var(--shake-px, 2px) * -0.5)) rotate(var(--shake-deg, 0.3deg)); }
          45% { transform: translate(calc(var(--shake-px, 2px) * -0.8), calc(var(--shake-px, 2px) * -0.4)) rotate(calc(var(--shake-deg, 0.3deg) * -0.8)); }
          60% { transform: translate(calc(var(--shake-px, 2px) * 0.7), calc(var(--shake-px, 2px) * 0.4)) rotate(calc(var(--shake-deg, 0.3deg) * 0.6)); }
          75% { transform: translate(calc(var(--shake-px, 2px) * -0.4), calc(var(--shake-px, 2px) * 0.2)) rotate(calc(var(--shake-deg, 0.3deg) * -0.3)); }
        }
        @keyframes cardSlamShakeB {
          0%, 100% { transform: translate(0, 0) rotate(0deg); }
          15% { transform: translate(calc(var(--shake-px, 2px) * -1), calc(var(--shake-px, 2px) * 0.5)) rotate(calc(var(--shake-deg, 0.3deg) * -1)); }
          30% { transform: translate(var(--shake-px, 2px), calc(var(--shake-px, 2px) * -0.5)) rotate(var(--shake-deg, 0.3deg)); }
          45% { transform: translate(calc(var(--shake-px, 2px) * -0.8), calc(var(--shake-px, 2px) * -0.4)) rotate(calc(var(--shake-deg, 0.3deg) * -0.8)); }
          60% { transform: translate(calc(var(--shake-px, 2px) * 0.7), calc(var(--shake-px, 2px) * 0.4)) rotate(calc(var(--shake-deg, 0.3deg) * 0.6)); }
          75% { transform: translate(calc(var(--shake-px, 2px) * -0.4), calc(var(--shake-px, 2px) * 0.2)) rotate(calc(var(--shake-deg, 0.3deg) * -0.3)); }
        }
        .recap-card-shake-a {
          animation: cardSlamShakeA 0.45s cubic-bezier(0.22, 1, 0.36, 1) forwards;
        }
        .recap-card-shake-b {
          animation: cardSlamShakeB 0.45s cubic-bezier(0.22, 1, 0.36, 1) forwards;
        }
        .page-searchlights-layer {
          position: fixed;
          inset: 0;
          pointer-events: none;
          overflow: hidden;
          z-index: 1;
          transition: opacity 0.8s ease-out;
        }
        .page-searchlights-layer.is-fading-out {
          opacity: 0;
        }
        .page-searchlight-beam {
          position: absolute;
          bottom: -12vh;
          width: 40vw;
          max-width: 520px;
          height: 125vh;
          pointer-events: none;
          clip-path: polygon(45% 100%, 55% 100%, 100% 0%, 0% 0%);
          transform-origin: bottom center;
          filter: blur(5px);
        }
        @keyframes pageSearchlightLeft {
          0%, 100% {
            transform: rotate(-34deg);
            opacity: 0.35;
          }
          50% {
            transform: rotate(26deg);
            opacity: 0.85;
          }
        }
        @keyframes pageSearchlightRight {
          0%, 100% {
            transform: rotate(34deg);
            opacity: 0.35;
          }
          50% {
            transform: rotate(-26deg);
            opacity: 0.85;
          }
        }
        .page-searchlight-beam.is-left {
          left: 10%;
          background: linear-gradient(to top, rgba(251, 191, 36, 0.42), rgba(251, 191, 36, 0.05) 82%, transparent);
          animation: pageSearchlightLeft 3.2s ease-in-out infinite;
        }
        .page-searchlight-beam.is-right {
          right: 10%;
          background: linear-gradient(to top, rgba(56, 189, 248, 0.42), rgba(56, 189, 248, 0.05) 82%, transparent);
          animation: pageSearchlightRight 3.2s ease-in-out infinite;
        }
      `}</style>
      {isPageSearchlights && (
        <div className={`page-searchlights-layer ${isFadingOut ? 'is-fading-out' : ''}`} aria-hidden="true">
          <div className="page-searchlight-beam is-left" />
          <div className="page-searchlight-beam is-right" />
        </div>
      )}
      {/* Mock Preview Controls Bar */}
      <div
        className="preview-controls-bar"
        style={{
          width: 'min(94vw, 540px)',
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '0.5rem',
          padding: '0.6rem 0.85rem',
          borderRadius: '14px',
          backgroundColor: 'var(--bg-panel)',
          border: '1px solid var(--border)',
          fontSize: '0.78rem',
          position: 'relative',
          zIndex: 10,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontWeight: 700 }}>
          <Award size={15} style={{ color: 'var(--amber)' }} />
          <span>Mock Badge Preview ({slideEightBadges.length})</span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem', cursor: 'pointer' }}>
            <span>Count:</span>
            <input
              type="number"
              min={1}
              max={19}
              value={badgeCount}
              onChange={(e) => setBadgeCount(Math.max(1, Math.min(19, Number(e.target.value) || 1)))}
              style={{ width: '48px', padding: '0.2rem 0.35rem', borderRadius: '6px', border: '1px solid var(--border)', background: 'var(--bg-card)', color: 'var(--text-main)', fontSize: '0.78rem' }}
            />
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={includeShame}
              onChange={(e) => setIncludeShame(e.target.checked)}
            />
            <span>+Shame</span>
          </label>
          <button
            type="button"
            className="btn-secondary"
            style={{ padding: '0.28rem 0.6rem', fontSize: '0.75rem', display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}
            onClick={() => startCeremony('positive', includeShame)}
          >
            <RotateCcw size={12} /> Replay
          </button>
          <button
            type="button"
            className="btn-icon-subtle"
            onClick={() => {
              const next = theme === 'dark' ? 'light' : 'dark';
              setTheme(next);
              if (next === 'light') {
                startCeremony('positive', includeShame, 'light');
              }
            }}
            title="Toggle Light/Dark theme (Light mode triggers 5s dim-to-dark intro)"
          >
            {theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
          </button>
        </div>
      </div>

      <FullScreenFireworksCanvas active={isFullScreenFireworks} />
      <FullScreenRainCanvas
        active={isDiamondRain}
        includeConfetti={isRainConfetti}
        includeGoldBars={isRainGoldBars}
      />
      {/* Exact MonthRecapModal Container */}
      <div style={{ position: 'relative', zIndex: 10 }}>
        {isRainbowChampionActive && <div className="rainbow-outer-aura" aria-hidden="true" />}
        <div
          className={`month-recap-container ceremony-mobile-floating ${ceremonyPhase !== 'done' && ceremonyPhase !== 'dimming' ? 'ceremony-glass-active' : ''} ${cardShakeClass} ${isDoubleSpinCard ? 'recap-card-shake-delayed' : ''} ${ceremonyPhase === 'slam' && ceremonyMode === 'shame' ? 'shame-shake' : ''
            } ${isShameCeremonyActive ? 'shame-mode-active' : ''} ${isPositiveChampionActive ? 'positive-champion-active' : ''
            } ${isRainbowChampionActive ? 'rainbow-champion-active' : ''}`}
          style={{
            '--shake-px': `${shakePx}px`,
            '--shake-deg': `${shakeDeg}deg`,
            width: 'min(94vw, 540px)',
            minHeight: '620px',
            maxHeight: '86vh',
            borderRadius: '24px',
            overflow: 'hidden',
            display: 'flex',
            flexDirection: 'column',
            position: 'relative',
            zIndex: 10,
            background: 'var(--bg-card)',
          }}
        >
          {isRainbowChampionActive && <div className="rainbow-border-ring" aria-hidden="true" />}
          {isFullBorderFire && <FullBorderFireCanvas />}
          <RecapCelebrationFX
            burstKey={fxBurstKey}
            mode={ceremonyMode}
            level={Math.max(1, activeLevel)}
            cardNum={slamIndex + 1}
          />
        {ceremonyMode === 'shame' && activeLevel > 0 && (
          <ShameBackdropOverlay level={activeLevel} isFadingOut={isFadingOut} />
        )}
        {ceremonyMode === 'positive' && activeLevel >= 2 && (
          <PositiveBackdropOverlay level={activeLevel} isFadingOut={isFadingOut} />
        )}

        {/* Top Header */}
        <div
          className="month-recap-top-header"
          style={{ position: 'absolute', top: 0, left: 0, right: 0, padding: '12px 16px 28px 16px', zIndex: 30, pointerEvents: 'none' }}
        >
          <div style={{ display: 'flex', gap: '5px', marginBottom: '10px' }}>
            {Array.from({ length: 9 }).map((_, i) => (
              <div key={i} className={`month-recap-progress-seg ${i < 7 ? 'is-filled' : ''} ${i === 7 ? 'is-active' : ''}`} />
            ))}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', pointerEvents: 'auto' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
              <span style={{ fontWeight: 700, fontSize: '0.85rem' }}>November 2026</span>
              <span style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>8 / 9</span>
            </div>
            <button type="button" className="btn-icon-subtle" onClick={() => setCeremonyPhase('done')} title="Skip to end">
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Slide 8 Body */}
        <div
          className="month-recap-body"
          style={{
            flex: 1,
            padding: '72px 22px 28px 22px',
            overflowY: 'auto',
            display: 'flex',
            flexDirection: 'column',
            gap: '0.85rem',
            position: 'relative',
            zIndex: 10,
          }}
        >
          {ceremonyPhase === 'done' && (
            <div className="recap-panel-enter" style={{ display: 'flex', justifyContent: 'center' }}>
              <button
                type="button"
                className="btn-icon-subtle"
                style={{
                  width: '30px',
                  height: '30px',
                  borderRadius: '50%',
                  border: '1px solid rgba(251, 191, 36, 0.45)',
                  color: 'var(--amber)',
                  background: 'rgba(251, 191, 36, 0.1)',
                }}
                title="Replay Unlock Ceremony"
                onClick={() => startCeremony('positive', includeShame, theme)}
              >
                <RotateCcw size={14} />
              </button>
            </div>
          )}

          {/* Pre-Badge Searchlight Intro (and 5s Dim-to-Dark stage when starting from Light Mode) */}
          {(ceremonyPhase === 'dimming' || ceremonyPhase === 'intro') && (
            <div className={`badge-slam-stage badge-ceremony-intro ${ceremonyMode === 'shame' ? 'is-shame' : ''}`} style={{ flexShrink: 0 }}>
              <div className={`searchlight-beam searchlight-left ${ceremonyMode === 'shame' ? 'is-shame' : ''}`} />
              <div className={`searchlight-beam searchlight-right ${ceremonyMode === 'shame' ? 'is-shame' : ''}`} />
              {ceremonyPhase === 'intro' && (
                <div className={`ceremony-intro-text ${ceremonyMode === 'shame' ? 'is-shame' : ''}`}>
                  {ceremonyMode === 'shame'
                    ? '🚨 Wall of Shame badges triggered!'
                    : 'Badges earned this month!'}
                </div>
              )}
            </div>
          )}

          {/* Gamified Badge Crashing Down & Locking-In Stage */}
          {(ceremonyPhase === 'slam' || ceremonyPhase === 'collapsing') && ceremonyList[slamIndex] && (
            <div style={{ position: 'relative', flexShrink: 0 }}>
              {ceremonyPhase === 'slam' && slamIndex >= 2 && (
                <div
                  key={`combo-${ceremonyMode}-${slamIndex}`}
                  className={`badge-combo-counter ${ceremonyMode === 'shame' ? 'is-shame' : ''}`}
                >
                  ×{slamIndex + 1}
                </div>
              )}
              <div
                key={`slam-stage-${ceremonyMode}-${ceremonyList[slamIndex].id}-${slamIndex}`}
                className={`badge-slam-stage ${ceremonyMode === 'shame' ? 'is-shame' : ''} ${ceremonyPhase === 'collapsing' ? 'is-collapsing' : ''}`}
              >
                <div className={`badge-shockwave-ring ${ceremonyMode === 'shame' ? 'is-shame' : ''}`} />
                <div className={`badge-crash-icon ${ceremonyMode === 'shame' ? 'is-shame' : ''} ${isDoubleSpinCard ? 'badge-card-double-spin' : ''}`}>
                  {ceremonyList[slamIndex].emoji || (ceremonyMode === 'shame' ? '🚨' : '🏆')}
                </div>
                <div className="badge-slam-copy">
                  <div
                    style={{
                      fontSize: '1.35rem',
                      fontWeight: 900,
                      color: ceremonyMode === 'shame' ? '#fecaca' : '#fff',
                      marginTop: '0.55rem',
                    }}
                  >
                    {ceremonyList[slamIndex].title}
                    {ceremonyList[slamIndex].is_repeatable && ceremonyList[slamIndex].times_earned > 0
                      ? ` ×${ceremonyList[slamIndex].times_earned}`
                      : ''}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* During Ceremony (after intro): Single Stacked Card View right below the Hero */}
          {(ceremonyPhase === 'slam' || ceremonyPhase === 'collapsing') && ceremonyList[slamIndex] && (
            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: '0.75rem',
                marginTop: '0.25rem',
                flexShrink: 0,
              }}
            >
              <div style={{ position: 'relative', width: 'min(100%, 300px)', paddingBottom: '18px' }}>
                {/* Subtle stacked card layers underneath */}
                {ceremonyList.length - slamIndex > 2 && (
                  <div
                    aria-hidden="true"
                    style={{
                      position: 'absolute',
                      inset: '0 0 18px 0',
                      transform: 'translateY(14px) scale(0.92)',
                      borderRadius: '14px',
                      background: 'var(--bg-panel)',
                      border: '1px solid var(--border)',
                      opacity: 0.45,
                      pointerEvents: 'none',
                    }}
                  />
                )}
                {ceremonyList.length - slamIndex > 1 && (
                  <div
                    aria-hidden="true"
                    style={{
                      position: 'absolute',
                      inset: '0 0 18px 0',
                      transform: 'translateY(7px) scale(0.96)',
                      borderRadius: '14px',
                      background: 'var(--bg-panel)',
                      border: '1px solid var(--border)',
                      opacity: 0.72,
                      pointerEvents: 'none',
                    }}
                  />
                )}

                {(() => {
                  const b = ceremonyList[slamIndex];
                  const isShame = Boolean(b.is_shame);
                  const pct =
                    !b.is_repeatable && Number(b.progress_target) > 0
                      ? Math.min(100, Math.round((Number(b.progress_current || 0) / Number(b.progress_target)) * 100))
                      : 100;
                  return (
                    <div
                      key={`stack-card-${ceremonyMode}-${b.id}-${slamIndex}`}
                      className={`${isShame ? 'badge-slot-just-slammed-shame' : 'badge-slot-just-slammed'} ${isDoubleSpinCard ? 'badge-card-double-spin' : ''}`}
                      style={{
                        position: 'relative',
                        background: isShame
                          ? 'linear-gradient(135deg, rgba(239, 68, 68, 0.24) 0%, rgba(127, 29, 29, 0.32) 100%)'
                          : b.is_repeatable
                            ? 'linear-gradient(135deg, rgba(245, 158, 11, 0.2) 0%, rgba(236, 72, 153, 0.16) 100%)'
                            : 'linear-gradient(135deg, rgba(99, 102, 241, 0.2) 0%, rgba(16, 185, 129, 0.16) 100%)',
                        border: isShame
                          ? '1px solid rgba(239, 68, 68, 0.7)'
                          : b.is_repeatable
                            ? '1px solid rgba(245, 158, 11, 0.55)'
                            : '1px solid rgba(16, 185, 129, 0.5)',
                        borderRadius: '14px',
                        padding: '0.85rem 0.9rem',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '0.32rem',
                        boxShadow: '0 10px 26px rgba(0, 0, 0, 0.35)',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.25rem' }}>
                        <span style={{ fontSize: '1.5rem' }}>{b.emoji || '🏆'}</span>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.25rem' }}>
                          {b.is_repeatable && b.times_earned > 0 && (
                            <span
                              style={{
                                fontSize: '0.64rem',
                                fontWeight: 900,
                                padding: '0.1rem 0.45rem',
                                borderRadius: '999px',
                                background: isShame ? 'rgba(239, 68, 68, 0.2)' : 'rgba(245, 158, 11, 0.2)',
                                color: isShame ? 'var(--red)' : 'var(--amber)',
                                border: isShame ? '1px solid rgba(239, 68, 68, 0.45)' : '1px solid rgba(245, 158, 11, 0.45)',
                              }}
                            >
                              ×{b.times_earned}
                            </span>
                          )}
                          <span className={`recap-badge-status ${isShame ? 'is-shame' : 'is-unlocked'}`}>
                            {isShame ? 'Shame 🚨' : 'Unlocked'}
                          </span>
                        </div>
                      </div>
                      {b.tier_label && (
                        <div
                          style={{
                            fontSize: '0.64rem',
                            fontWeight: 700,
                            textTransform: 'uppercase',
                            color: isShame ? 'var(--red)' : b.is_repeatable ? 'var(--amber)' : 'var(--primary)',
                            letterSpacing: '0.04em',
                          }}
                        >
                          {b.tier_label}
                        </div>
                      )}
                      <div className={`recap-badge-title ${isShame ? 'is-shame-unlocked' : ''}`} style={{ fontWeight: 800, fontSize: '0.92rem' }}>
                        {b.title}
                      </div>
                      <div className={`recap-badge-sub ${isShame ? 'is-shame-unlocked' : 'is-unlocked'}`} style={{ fontSize: '0.74rem', lineHeight: 1.35 }}>
                        {b.subtitle}
                      </div>
                      {!b.is_repeatable && b.progress_text && (
                        <div style={{ marginTop: '0.2rem' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.65rem', color: 'var(--text-muted)', marginBottom: '2px' }}>
                            <span>Progress</span>
                            <strong>{b.progress_text}</strong>
                          </div>
                          <div style={{ height: '4px', background: 'rgba(148, 163, 184, 0.25)', borderRadius: '2px', overflow: 'hidden' }}>
                            <div style={{ width: `${pct}%`, height: '100%', background: '#10b981' }} />
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}
              </div>
            </div>
          )}

          {/* Once Done: Full Badge Grid (rapid-fire slam one by one) */}
          {ceremonyPhase === 'done' && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '0.55rem' }}>
              {slideEightBadges.map((b, idx) => {
                const isShame = Boolean(b.is_shame);
                const hasSlammed = idx < gridSlamCount;
                const pct =
                  !b.is_repeatable && Number(b.progress_target) > 0
                    ? Math.min(100, Math.round((Number(b.progress_current || 0) / Number(b.progress_target)) * 100))
                    : 100;

                return (
                  <div
                    key={b.id}
                    className={hasSlammed ? 'badge-grid-rapid-slam badge-slot-locked-in' : ''}
                    style={{
                      opacity: hasSlammed ? undefined : 0,
                      transform: hasSlammed ? undefined : 'scale(1.25)',
                      pointerEvents: hasSlammed ? undefined : 'none',
                      background: isShame
                        ? 'linear-gradient(135deg, rgba(239, 68, 68, 0.22) 0%, rgba(127, 29, 29, 0.28) 100%)'
                        : b.is_repeatable
                          ? 'linear-gradient(135deg, rgba(245, 158, 11, 0.18) 0%, rgba(236, 72, 153, 0.14) 100%)'
                          : 'linear-gradient(135deg, rgba(99, 102, 241, 0.16) 0%, rgba(16, 185, 129, 0.14) 100%)',
                      border: isShame
                        ? '1px solid rgba(239, 68, 68, 0.65)'
                        : b.is_repeatable
                          ? '1px solid rgba(245, 158, 11, 0.5)'
                          : '1px solid rgba(16, 185, 129, 0.45)',
                      borderRadius: '12px',
                      padding: '0.7rem 0.65rem',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '0.28rem',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.25rem' }}>
                      <span style={{ fontSize: '1.35rem' }}>{b.emoji || '🏆'}</span>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '0.25rem', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                        {b.is_repeatable && b.times_earned > 0 && (
                          <span
                            style={{
                              fontSize: '0.62rem',
                              fontWeight: 900,
                              padding: '0.1rem 0.42rem',
                              borderRadius: '999px',
                              background: isShame ? 'rgba(239, 68, 68, 0.2)' : 'rgba(245, 158, 11, 0.2)',
                              color: isShame ? 'var(--red)' : 'var(--amber)',
                              border: isShame ? '1px solid rgba(239, 68, 68, 0.45)' : '1px solid rgba(245, 158, 11, 0.45)',
                            }}
                          >
                            ×{b.times_earned}
                          </span>
                        )}
                        <span className={`recap-badge-status ${isShame ? 'is-shame' : 'is-unlocked'}`}>
                          {isShame ? 'Shame 🚨' : 'Unlocked'}
                        </span>
                      </div>
                    </div>
                    {b.tier_label && (
                      <div
                        style={{
                          fontSize: '0.62rem',
                          fontWeight: 700,
                          textTransform: 'uppercase',
                          color: isShame ? 'var(--red)' : b.is_repeatable ? 'var(--amber)' : 'var(--primary)',
                          letterSpacing: '0.04em',
                        }}
                      >
                        {b.tier_label}
                      </div>
                    )}
                    <div className={`recap-badge-title ${isShame ? 'is-shame-unlocked' : ''}`} style={{ fontWeight: 800, fontSize: '0.82rem' }}>
                      {b.title}
                    </div>
                    <div className={`recap-badge-sub ${isShame ? 'is-shame-unlocked' : 'is-unlocked'}`} style={{ fontSize: '0.69rem', lineHeight: 1.3 }}>
                      {b.subtitle}
                    </div>
                    {!b.is_repeatable && b.progress_text && (
                      <div style={{ marginTop: 'auto', paddingTop: '0.2rem' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.63rem', color: 'var(--text-muted)', marginBottom: '2px' }}>
                          <span>Progress</span>
                          <strong>{b.progress_text}</strong>
                        </div>
                        <div style={{ height: '4px', background: 'rgba(148, 163, 184, 0.25)', borderRadius: '2px', overflow: 'hidden' }}>
                          <div style={{ width: `${pct}%`, height: '100%', background: '#10b981' }} />
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Bottom Fire Effect + "You're on fire!" on Card 5+, "BADGE COLLECTOR!" on Card 10+ */}
        {isBottomFire && (
          <div className={`on-fire-bottom-layer ${isFadingOut ? 'is-fading-out' : ''}`} aria-hidden="true">
            <BottomFireCanvas />
            <div className="on-fire-text-stack">
              {slamIndex >= 9 && (
                <div className="badge-collector-label">BADGE COLLECTOR!</div>
              )}
              <div className="on-fire-label">🔥 You&apos;re on fire!</div>
            </div>
          </div>
        )}
        </div>
      </div>
    </div>
  );
}
