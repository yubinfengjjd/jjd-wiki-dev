import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { motion } from 'motion/react';
import { api, PaperFigureNote, PaperNoteResponse } from '../api';
import { renderMarkdown } from '../markdown';

const DRAWER_SPRING = { type: 'spring', stiffness: 380, damping: 38, mass: 0.9 } as const;

const EMPTY_ENV = { titles: new Map<string, string>(), hiddenSources: new Set<string>() };

/** Iron Law 7 disclosure notes (`notes/fig01_notes.md` …) as a slide-over reader. */
export function PaperNotesDrawer({
  workflowId,
  note,
  figureLabel,
  onClose,
}: {
  workflowId: string;
  note: PaperFigureNote;
  figureLabel?: string;
  onClose: () => void;
}) {
  const [body, setBody] = useState<PaperNoteResponse | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [onClose]);

  useEffect(() => {
    const ctrl = new AbortController();
    setBody(null);
    setError('');
    api.paperNote(workflowId, note.name, ctrl.signal).then(
      (res) => {
        if (!ctrl.signal.aborted) setBody(res);
      },
      (err: Error) => {
        if (!ctrl.signal.aborted) setError(err.message);
      },
    );
    return () => ctrl.abort();
  }, [workflowId, note.name]);

  const html = useMemo(
    () => (body ? renderMarkdown(body.text, EMPTY_ENV) : ''),
    [body],
  );

  const drawer = (
    <motion.div
      className="ed-drawer-backdrop"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.18 }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <motion.aside
        className="ed-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${note.title} 披露笔记`}
        initial={{ x: '100%' }}
        animate={{ x: 0 }}
        exit={{ x: '100%' }}
        transition={DRAWER_SPRING}
      >
        <button type="button" className="ed-btn small ed-drawer-close" onClick={onClose}>关闭 (Esc)</button>
        <header className="ed-drawer-head">
          <div className="ed-drawer-badges">
            <span className="ed-craft-badge gold">铁律 7 · 披露笔记</span>
            {figureLabel && <span className="ed-craft-badge tier">{figureLabel}</span>}
          </div>
          <h2>{note.title || note.name}</h2>
          <p className="ed-drawer-id"><code>{note.name}</code> · {(note.size / 1024).toFixed(1)} KB</p>
        </header>
        <div className="ed-drawer-body">
          {error ? (
            <p className="notice error" role="alert">读取披露笔记失败：{error}</p>
          ) : !body ? (
            <p className="notice" role="status">正在加载披露笔记…</p>
          ) : (
            <div className="ed-note-markdown" dangerouslySetInnerHTML={{ __html: html }} />
          )}
        </div>
      </motion.aside>
    </motion.div>
  );

  return typeof document !== 'undefined' && document.body ? createPortal(drawer, document.body) : drawer;
}
