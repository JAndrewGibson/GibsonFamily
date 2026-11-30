import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Info } from 'lucide-react';

/**
 * Compact information "i" icon that shows explanatory text on hover (title)
 * and toggles a viewport-clamped floating popover on tap/click so tooltips
 * never spill off any edge of the screen or get clipped by scroll containers.
 */
export default function InfoTip({ text, size = 14, align = 'left' }) {
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState(null);
  const wrapRef = useRef(null);
  const btnRef = useRef(null);
  const popoverRef = useRef(null);

  const updatePosition = useCallback(() => {
    const btnEl = btnRef.current;
    const popEl = popoverRef.current;
    if (!btnEl || !popEl) return;

    const btnRect = btnEl.getBoundingClientRect();
    const viewportW = document.documentElement.clientWidth || window.innerWidth;
    const viewportH = window.innerHeight;

    // Close automatically if the trigger scrolled completely out of view
    if (
      btnRect.bottom < 0 ||
      btnRect.top > viewportH ||
      btnRect.right < 0 ||
      btnRect.left > viewportW
    ) {
      setOpen(false);
      return;
    }

    const MARGIN = 12;
    const GAP = 8;
    const maxW = Math.max(160, Math.min(290, viewportW - MARGIN * 2));
    const popRect = popEl.getBoundingClientRect();
    const popW = Math.min(popRect.width || maxW, maxW);
    const popH = popRect.height || 64;

    let rawLeft;
    if (align === 'right') {
      rawLeft = btnRect.right - popW;
    } else if (align === 'center') {
      rawLeft = btnRect.left + btnRect.width / 2 - popW / 2;
    } else {
      rawLeft = btnRect.left;
    }

    const clampedLeft = Math.max(MARGIN, Math.min(rawLeft, viewportW - popW - MARGIN));

    const belowTop = btnRect.bottom + GAP;
    const aboveTop = btnRect.top - GAP - popH;
    let clampedTop;
    if (belowTop + popH <= viewportH - MARGIN) {
      clampedTop = belowTop;
    } else if (aboveTop >= MARGIN) {
      clampedTop = aboveTop;
    } else {
      clampedTop = Math.max(MARGIN, Math.min(belowTop, viewportH - popH - MARGIN));
    }

    setCoords({
      left: Math.round(clampedLeft),
      top: Math.round(clampedTop),
      maxWidth: Math.round(maxW),
    });
  }, [align]);

  useLayoutEffect(() => {
    if (!open) {
      setCoords(null);
      return;
    }
    updatePosition();
  }, [open, text, updatePosition]);

  useEffect(() => {
    if (!open) return;
    const handleOutside = (e) => {
      const target = e.target;
      const inWrap = wrapRef.current && wrapRef.current.contains(target);
      const inPop = popoverRef.current && popoverRef.current.contains(target);
      if (!inWrap && !inPop) {
        setOpen(false);
      }
    };
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') {
        setOpen(false);
      }
    };
    const handleViewportChange = () => {
      updatePosition();
    };

    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('touchstart', handleOutside);
    document.addEventListener('keydown', handleKeyDown);
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('scroll', handleViewportChange, true);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('touchstart', handleOutside);
      document.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('resize', handleViewportChange);
      window.removeEventListener('scroll', handleViewportChange, true);
    };
  }, [open, updatePosition]);

  if (!text) return null;

  const popoverNode =
    open && typeof document !== 'undefined'
      ? createPortal(
          <span
            ref={popoverRef}
            className="infotip-popover infotip-portal"
            role="tooltip"
            style={{
              left: coords ? `${coords.left}px` : '12px',
              top: coords ? `${coords.top}px` : '12px',
              maxWidth: coords ? `${coords.maxWidth}px` : 'calc(100vw - 24px)',
              visibility: coords ? 'visible' : 'hidden',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            {text}
          </span>,
          document.body
        )
      : null;

  return (
    <span className="infotip-wrap" ref={wrapRef}>
      <button
        ref={btnRef}
        type="button"
        className={`infotip-btn ${open ? 'active' : ''}`}
        title={text}
        aria-label="More information"
        aria-expanded={open}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((prev) => !prev);
        }}
      >
        <Info size={size} />
      </button>
      {popoverNode}
    </span>
  );
}
