import React, { useEffect, useRef, useState } from 'react';

export interface TourStepDef {
  id: string;
  selector: string;
  title: string;
  body: string;
}

export const ALL_TOUR_STEPS: TourStepDef[] = [
  {
    id: 'upload-area',
    selector: '#tour-upload-area',
    title: '1. Upload area',
    body: 'Choose files or a folder, or drop them here. ZIP files are opened automatically.',
  },
  {
    id: 'accepted-types',
    selector: '#tour-accepted-types',
    title: '2. Accepted types and limits',
    body: 'See every supported format plus the limits (max 50 MB/file, 500 files/batch, 500 MB total).',
  },
  {
    id: 'step-tabs',
    selector: '#tour-step-tabs',
    title: '3. Step tabs',
    body: 'Follow your upload as it moves from Upload to Reading, Results, and Check and edit.',
  },
  {
    id: 'link-google',
    selector: '#tour-link-google',
    title: '4. Link Google button',
    body: 'Link your Google account for one-click sign-in later.',
  },
  {
    id: 'export-account',
    selector: '#export-account-card',
    title: '5. Export Account Data card',
    body: 'Saves all your batches, documents, and reviewed fields as JSON & CSV. Use it anytime to keep a permanent local backup.',
  },
  {
    id: 'past-uploads',
    selector: '#tour-past-uploads',
    title: '6. Past uploads tab',
    body: 'Where all your earlier uploads are saved so you can open, delete, or send them later.',
  },
];

export type TipKey = 'reading' | 'results' | 'check' | 'personal' | 'send' | 'past';

export const TIP_CONTENT: Record<TipKey, { title: string; body: string }> = {
  reading: {
    title: 'Tip · Reading',
    body: 'Finished files can be opened right away while others are still being read.',
  },
  results: {
    title: 'Tip · Results',
    body: 'Use the folder filter, View Personal Information, Download ZIP, and the More menu to explore or export your batch.',
  },
  check: {
    title: 'Tip · Check and edit',
    body: 'Compare the page with the extracted details, correct anything that needs fixing, and mark it as reviewed.',
  },
  personal: {
    title: 'Tip · Personal Information',
    body: 'Sensitive values are hidden by default until Reveal is chosen.',
  },
  send: {
    title: 'Tip · Send PDF',
    body: 'The PDF is protected by the password you choose here, and the recipient will need that password to open it.',
  },
  past: {
    title: 'Tip · Past uploads',
    body: 'Open reopens a batch in Results, Delete removes it permanently, and Send emails a password-protected PDF.',
  },
};

export const GuidedTourOverlay: React.FC<{
  steps: TourStepDef[];
  stepIndex: number;
  onNext: () => void;
  onPrev: () => void;
  onSkip: () => void;
  onFinish: () => void;
}> = ({ steps, stepIndex, onNext, onPrev, onSkip, onFinish }) => {
  const [rect, setRect] = useState<DOMRect | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const current = steps[stepIndex];
  const isLast = stepIndex === steps.length - 1;

  useEffect(() => {
    const prevFocus = document.activeElement as HTMLElement | null;
    cardRef.current?.focus();
    return () => {
      prevFocus?.focus?.();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onSkip();
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        if (isLast) onFinish();
        else onNext();
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        if (stepIndex > 0) onPrev();
      } else if (e.key === 'Tab' && cardRef.current) {
        const focusables = Array.from(
          cardRef.current.querySelectorAll<HTMLElement>('button:not([disabled])')
        );
        if (focusables.length === 0) return;
        const idx = focusables.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey) {
          if (idx <= 0) {
            e.preventDefault();
            focusables[focusables.length - 1].focus();
          }
        } else if (idx === focusables.length - 1 || idx === -1) {
          e.preventDefault();
          focusables[0].focus();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isLast, stepIndex, onNext, onPrev, onSkip, onFinish]);

  useEffect(() => {
    if (!current) return;
    const updateRect = () => {
      const el = document.querySelector(current.selector);
      if (el) {
        setRect(el.getBoundingClientRect());
      } else {
        setRect(null);
      }
    };

    const el = document.querySelector(current.selector);
    if (el) {
      el.scrollIntoView({ behavior: 'auto', block: 'center', inline: 'nearest' });
    }
    const t = window.setTimeout(updateRect, 120);
    window.addEventListener('resize', updateRect);
    window.addEventListener('scroll', updateRect, true);
    return () => {
      window.clearTimeout(t);
      window.removeEventListener('resize', updateRect);
      window.removeEventListener('scroll', updateRect, true);
    };
  }, [current]);

  if (!current) return null;

  const vw = typeof window !== 'undefined' ? window.innerWidth : 1200;
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800;
  const cardWidth = Math.min(360, vw - 24);
  let top = Math.max(16, vh / 2 - 90);
  let left = Math.max(12, vw / 2 - cardWidth / 2);

  if (rect) {
    const spaceBelow = vh - rect.bottom;
    if (spaceBelow >= 190) {
      top = Math.min(vh - 185, rect.bottom + 12);
    } else if (rect.top >= 190) {
      top = Math.max(12, rect.top - 180);
    } else {
      top = Math.max(12, Math.min(vh - 190, rect.top + 12));
    }
    left = Math.max(12, Math.min(vw - cardWidth - 12, rect.left));
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Guided tour"
      onClick={onSkip}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1200,
        background: 'rgba(2, 6, 23, 0.65)',
        pointerEvents: 'auto',
      }}
    >
      {rect && (
        <div
          style={{
            position: 'fixed',
            top: Math.max(0, rect.top - 6),
            left: Math.max(0, rect.left - 6),
            width: rect.width + 12,
            height: rect.height + 12,
            borderRadius: '10px',
            border: '2px solid #38bdf8',
            boxShadow: '0 0 0 9999px rgba(2, 6, 23, 0.52), 0 0 24px rgba(56, 189, 248, 0.45)',
            pointerEvents: 'none',
          }}
        />
      )}
      <div
        ref={cardRef}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
        style={{
          position: 'fixed',
          top,
          left,
          width: cardWidth,
          padding: '16px 18px',
          borderRadius: '10px',
          background: '#0f172a',
          color: '#f8fafc',
          border: '1px solid #38bdf8',
          boxShadow: '0 18px 40px rgba(0,0,0,0.65)',
          zIndex: 1201,
          outline: 'none',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
          <span style={{ fontSize: '11px', fontWeight: 700, color: '#38bdf8', letterSpacing: '0.04em' }}>
            TOUR · STEP {stepIndex + 1} OF {steps.length}
          </span>
          <button
            type="button"
            className="sec"
            aria-label="Skip guided tour"
            style={{ fontSize: '11px', padding: '2px 8px', minHeight: '24px', color: '#f8fafc', background: '#1e293b', borderColor: '#475569' }}
            onClick={onSkip}
          >
            Skip
          </button>
        </div>
        <div style={{ fontSize: '15px', fontWeight: 700, color: '#f8fafc', marginBottom: '6px' }}>
          {current.title}
        </div>
        <div style={{ fontSize: '13px', color: '#cbd5e1', lineHeight: 1.45, marginBottom: '14px' }}>
          {current.body}
        </div>
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px' }}>
          <button
            type="button"
            className="sec"
            aria-label="Previous tour step"
            disabled={stepIndex === 0}
            onClick={onPrev}
            style={{ fontSize: '12px', padding: '5px 12px', color: '#f8fafc', background: '#1e293b', borderColor: '#475569' }}
          >
            Back
          </button>
          <button
            type="button"
            className="pri"
            aria-label={isLast ? 'Finish tour' : 'Next tour step'}
            onClick={isLast ? onFinish : onNext}
            style={{ fontSize: '12px', padding: '5px 14px' }}
          >
            {isLast ? 'Finish' : 'Next'}
          </button>
        </div>
      </div>
    </div>
  );
};

export const OneTimeTipBanner: React.FC<{
  tipKey: TipKey;
  onDismiss: () => void;
}> = ({ tipKey, onDismiss }) => {
  const tip = TIP_CONTENT[tipKey];
  if (!tip) return null;
  return (
    <div
      role="status"
      style={{
        position: 'fixed',
        right: '18px',
        bottom: '18px',
        maxWidth: '360px',
        zIndex: 1350,
        background: '#0f172a',
        color: '#f8fafc',
        border: '1px solid #22d3ee',
        borderRadius: '10px',
        padding: '12px 14px',
        boxShadow: '0 14px 32px rgba(0, 0, 0, 0.55)',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '4px' }}>
        <strong style={{ fontSize: '13px', color: '#22d3ee' }}>{tip.title}</strong>
        <button
          type="button"
          className="sec"
          aria-label={`Dismiss ${tip.title}`}
          onClick={onDismiss}
          style={{ fontSize: '11px', padding: '2px 10px', minHeight: '24px', color: '#f8fafc', background: '#1e293b', borderColor: '#475569' }}
        >
          Got it
        </button>
      </div>
      <div style={{ fontSize: '12.5px', color: '#e2e8f0', lineHeight: 1.45 }}>
        {tip.body}
      </div>
    </div>
  );
};

export const PrivacyChoiceModal: React.FC<{
  busy: boolean;
  onChoose: (allowExternalAi: boolean) => void;
}> = ({ busy, onChoose }) => (
  <div
    role="dialog"
    aria-modal="true"
    aria-label="Document Privacy Choice"
    style={{
      position: 'fixed',
      inset: 0,
      background: 'rgba(2, 6, 23, 0.72)',
      zIndex: 1250,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      padding: '16px',
    }}
  >
    <div
      style={{
        width: '100%',
        maxWidth: '480px',
        padding: '22px',
        borderRadius: '12px',
        background: '#0f172a',
        color: '#f8fafc',
        border: '1px solid #334155',
        boxShadow: '0 20px 44px rgba(0,0,0,0.6)',
      }}
    >
      <div style={{ fontSize: '11px', fontWeight: 700, color: '#38bdf8', marginBottom: '6px' }}>
        ONE-TIME PRIVACY CHOICE
      </div>
      <h2 style={{ marginTop: 0, marginBottom: '8px', fontSize: '18px', color: '#f8fafc' }}>
        How should your documents be processed?
      </h2>
      <p style={{ marginBottom: '16px', lineHeight: 1.5, fontSize: '13.5px', color: '#cbd5e1' }}>
        Choose whether outside AI services may assist with handwriting and complex layouts, or if all files must stay strictly on this server. You can change this anytime in Settings.
      </p>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
        <button
          type="button"
          className="pri"
          disabled={busy}
          onClick={() => onChoose(true)}
          style={{ textAlign: 'left', padding: '12px 14px', height: 'auto' }}
        >
          <div style={{ fontWeight: 700, fontSize: '14px' }}>Allow outside AI services</div>
          <div style={{ fontSize: '12px', opacity: 0.92, marginTop: '3px', fontWeight: 400 }}>
            Best for handwriting and messy scans when enabled on the server.
          </div>
        </button>
        <button
          type="button"
          className="sec"
          disabled={busy}
          onClick={() => onChoose(false)}
          style={{ textAlign: 'left', padding: '12px 14px', height: 'auto', background: '#1e293b', color: '#f8fafc', borderColor: '#475569' }}
        >
          <div style={{ fontWeight: 700, fontSize: '14px' }}>Server-only (local only)</div>
          <div style={{ fontSize: '12px', color: '#cbd5e1', marginTop: '3px', fontWeight: 400 }}>
            Uses only on-server OCR and local rules. Nothing is ever sent to outside AI services.
          </div>
        </button>
      </div>
    </div>
  </div>
);

export const SettingsModal: React.FC<{
  allowExternalAi: boolean;
  busy: boolean;
  onChangePrivacy: (allowExternalAi: boolean) => void;
  onReplayTour: () => void;
  onResetTips: () => void;
  onClose: () => void;
}> = ({ allowExternalAi, busy, onChangePrivacy, onReplayTour, onResetTips, onClose }) => (
  <div
    role="dialog"
    aria-modal="true"
    aria-label="Account Settings"
    onClick={onClose}
    style={{
      position: 'fixed',
      inset: 0,
      background: 'rgba(2, 6, 23, 0.72)',
      zIndex: 1200,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      padding: '16px',
    }}
  >
    <div
      style={{
        width: '100%',
        maxWidth: '460px',
        padding: '20px',
        borderRadius: '12px',
        background: '#0f172a',
        color: '#f8fafc',
        border: '1px solid #334155',
        boxShadow: '0 20px 44px rgba(0,0,0,0.6)',
      }}
      onClick={(e) => e.stopPropagation()}
    >
      <h3 style={{ marginTop: 0, marginBottom: '6px', color: '#f8fafc' }}>Settings</h3>
      <p style={{ marginBottom: '14px', fontSize: '13px', color: '#cbd5e1' }}>
        Manage your document processing privacy and onboarding helpers.
      </p>

      <div
        style={{
          padding: '12px 14px',
          borderRadius: '8px',
          border: '1px solid #334155',
          background: '#1e293b',
          marginBottom: '14px',
        }}
      >
        <div style={{ fontWeight: 600, fontSize: '13.5px', marginBottom: '8px', color: '#f8fafc' }}>
          Document AI Privacy
        </div>
        <label style={{ display: 'flex', alignItems: 'flex-start', gap: '8px', cursor: 'pointer', marginBottom: '8px' }}>
          <input
            type="radio"
            name="privacy-mode"
            checked={allowExternalAi}
            disabled={busy}
            onChange={() => onChangePrivacy(true)}
            style={{ width: 'auto', marginTop: '3px' }}
          />
          <div>
            <div style={{ fontSize: '13px', fontWeight: 600, color: '#f8fafc' }}>Allow outside AI services</div>
            <div style={{ fontSize: '12px', color: '#cbd5e1' }}>
              Uses external AI models for handwriting and complex documents when available.
            </div>
          </div>
        </label>
        <label style={{ display: 'flex', alignItems: 'flex-start', gap: '8px', cursor: 'pointer' }}>
          <input
            type="radio"
            name="privacy-mode"
            checked={!allowExternalAi}
            disabled={busy}
            onChange={() => onChangePrivacy(false)}
            style={{ width: 'auto', marginTop: '3px' }}
          />
          <div>
            <div style={{ fontSize: '13px', fontWeight: 600, color: '#f8fafc' }}>Server-only (local only)</div>
            <div style={{ fontSize: '12px', color: '#cbd5e1' }}>
              Documents stay on this server only — nothing is sent outside.
            </div>
          </div>
        </label>
      </div>

      <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '14px' }}>
        <button type="button" className="sec" onClick={onReplayTour} style={{ fontSize: '12px', color: '#f8fafc', background: '#1e293b', borderColor: '#475569' }}>
          Take the tour
        </button>
        <button type="button" className="sec" onClick={onResetTips} style={{ fontSize: '12px', color: '#f8fafc', background: '#1e293b', borderColor: '#475569' }}>
          Reset One-Time Tips
        </button>
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <button type="button" className="pri" onClick={onClose}>
          Done
        </button>
      </div>
    </div>
  </div>
);
