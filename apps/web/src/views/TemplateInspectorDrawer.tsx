import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { AnimatePresence, motion } from 'motion/react';
import {
  api,
  imageOf,
  isItem,
  LayoutMeta,
  pageHref,
  PaperOriginRef,
  studioHref,
  TemplateMeta,
} from '../api';
import { LANGUAGE } from '../components';
import { pageLink } from '../nav';
import { JournalSkinApplications } from './JournalSkinApplications';

export interface InspectorTarget {
  path: string;
  meta: LayoutMeta | TemplateMeta;
  sourceLinks?: { path: string; title: string }[];
  paperOrigins?: PaperOriginRef[];
  interfaces?: string[];
}

const DRAWER_SPRING = { type: 'spring', stiffness: 380, damping: 38, mass: 0.9 } as const;

export function craftOf(item: { meta: LayoutMeta | TemplateMeta; craft_tier?: string }) {
  return (item.craft_tier as 'gold' | 'standard' | 'legacy' | undefined)
    ?? (item.meta.type === 'template' ? item.meta.craft_tier : undefined);
}

export function interfacesOf(item: InspectorTarget): string[] {
  const own = item.interfaces ?? (item.meta.type === 'template' ? item.meta.interfaces : undefined) ?? [];
  return [...new Set(own)];
}

function useCopy(): [string | null, (key: string, text: string) => void] {
  const [copied, setCopied] = useState<string | null>(null);
  const copy = (key: string, text: string) => {
    void navigator.clipboard?.writeText(text).then(
      () => {
        setCopied(key);
        setTimeout(() => setCopied((v) => (v === key ? null : v)), 1600);
      },
      () => setCopied(`fail-${key}`),
    );
  };
  return [copied, copy];
}

function CopyBlock({ blockKey, label, text, copied, onCopy }: {
  blockKey: string;
  label: string;
  text: string;
  copied: string | null;
  onCopy: (key: string, text: string) => void;
}) {
  return (
    <section className="ed-drawer-section">
      <h3>{label}</h3>
      <div className="ed-copy-block">
        <pre>{text}</pre>
        <div className="ed-copy-actions">
          <button type="button" className="ed-btn small" onClick={() => onCopy(blockKey, text)}>
            {copied === blockKey ? '已复制' : '复制'}
          </button>
        </div>
      </div>
    </section>
  );
}

export function TemplateInspectorDrawer({
  target,
  onClose,
  onRequestDelete,
}: {
  target: InspectorTarget;
  onClose: () => void;
  onRequestDelete?: (meta: TemplateMeta, path: string) => void;
}) {
  const { meta } = target;
  const [copied, copy] = useCopy();
  const [zoomed, setZoomed] = useState(false);
  const [detailInterfaces, setDetailInterfaces] = useState<string[] | null>(null);

  const isTemplate = meta.type === 'template';
  const craft = craftOf(target);
  const preview = imageOf(meta);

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

  // The listing summary already carries bound interface slugs; the page detail adds
  // contract-declared interfaces as a supplement (deduped, slugs only).
  useEffect(() => {
    let active = true;
    api.page(target.path)
      .then((detail) => {
        if (!active || !detail.input_contract) return;
        const slugs = detail.input_contract.tables.map((t) => t.interface).filter(Boolean);
        if (slugs.length) setDetailInterfaces(slugs);
      })
      .catch(() => undefined);
    return () => { active = false; };
  }, [target.path]);

  const interfaces = [...new Set([...interfacesOf(target), ...(detailInterfaces ?? [])])];
  const useCmd = isTemplate ? `rwiki use ${meta.id} --project <PROJECT_DIR>` : '';
  const ceoPrompt = isTemplate
    ? `请使用知识库模板 ${meta.id}（${meta.title}）绘制 ${(meta.chart_types ?? []).join('、') || '目标图型'}，输入数据遵循接口 ${interfaces.join('、') || '标准接口'} 规范并输出顶刊级成图。`
    : '';

  return (
    <>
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
          aria-label={`${meta.title} 模版检视`}
          initial={{ x: '100%' }}
          animate={{ x: 0 }}
          exit={{ x: '100%' }}
          transition={DRAWER_SPRING}
        >
          <button type="button" className="ed-btn small ed-drawer-close" onClick={onClose}>关闭 (Esc)</button>
          <header className="ed-drawer-head">
            <div className="ed-drawer-badges">
              {craft === 'gold' && <span className="ed-craft-badge gold">★ GOLD</span>}
              {craft === 'legacy' && <span className="ed-craft-badge tier">历史底座</span>}
              {(!craft || craft === 'standard') && isTemplate && <span className="ed-craft-badge tier">标准底座</span>}
              {isTemplate && meta.style_tier === 'default' && <span className="ed-impl-default">★ 槽位默认</span>}
              {isTemplate && meta.journal_style && <span className="ed-craft-badge tier">{meta.journal_style}</span>}
              {'language' in meta && (
                <span className={`lang-pill lang-${String(meta.language).toLowerCase()}`}>
                  {LANGUAGE[meta.language] ?? meta.language}
                </span>
              )}
            </div>
            <h2>{meta.title}</h2>
            <p className="ed-drawer-id"><code>{isItem(meta) && 'id' in meta ? meta.id : target.path}</code></p>
          </header>

          <div className="ed-drawer-body">
            <button type="button" className="ed-drawer-preview" onClick={() => setZoomed(true)} title="点击放大检阅">
              {preview ? <img src={preview} alt={`${meta.title} 预览`} /> : <span className="preview-empty">暂无预览图</span>}
            </button>

            {interfaces.length > 0 && (
              <section className="ed-drawer-section">
                <h3>绑定标准数据接口（{interfaces.length}）</h3>
                <div className="ed-iface-list">
                  {interfaces.map((slug) => (
                    <a key={slug} className="ed-iface-pill" {...pageLink(`interfaces/${slug}.md`)} onClick={onClose}>
                      {slug}
                    </a>
                  ))}
                </div>
              </section>
            )}

            {isTemplate && (
              <>
                <CopyBlock
                  blockKey="use"
                  label="一键套用（rwiki use）"
                  text={useCmd}
                  copied={copied}
                  onCopy={copy}
                />
                <CopyBlock
                  blockKey="prompt"
                  label="CEO-JJD 出图提示词"
                  text={ceoPrompt}
                  copied={copied}
                  onCopy={copy}
                />
              </>
            )}

            {target.paperOrigins && target.paperOrigins.length > 0 && (
              <section className="ed-drawer-section">
                <h3>论文复用来源</h3>
                <div className="ed-iface-list">
                  {target.paperOrigins.map((origin) => (
                    <a key={origin.workflow_id} className="ed-iface-pill" href={`#/papers/${encodeURIComponent(origin.workflow_id)}`} onClick={onClose}>
                      {origin.title || origin.workflow_id}
                    </a>
                  ))}
                </div>
              </section>
            )}

            {isTemplate && <JournalSkinApplications templateId={meta.id} compact onNavigate={onClose} />}

            <div className="ed-drawer-actions">
              <a className="ed-btn primary" href={isTemplate ? studioHref(meta.id) : pageHref(target.path)}>
                {isTemplate ? '打开工作台' : '查看图样'}
              </a>
              <a className="ed-btn" {...pageLink(target.path)} onClick={onClose}>完整详情页</a>
              {isTemplate && onRequestDelete && (
                <button type="button" className="ed-btn danger" onClick={() => onRequestDelete(meta, target.path)}>
                  删除模版
                </button>
              )}
            </div>
          </div>
        </motion.aside>
      </motion.div>

      <AnimatePresence>
        {zoomed && preview && createPortal(
          <motion.div
            className="ed-drawer-backdrop"
            style={{ zIndex: 90, alignItems: 'center', justifyContent: 'center' }}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => setZoomed(false)}
            role="dialog"
            aria-modal="true"
            aria-label={`${meta.title} 高清预览`}
          >
            <motion.img
              src={preview}
              alt={`${meta.title} 高清预览`}
              initial={{ scale: 0.92, opacity: 0 }}
              animate={{ scale: 1, opacity: 1 }}
              exit={{ scale: 0.96, opacity: 0 }}
              transition={DRAWER_SPRING}
              style={{ maxWidth: 'min(1200px, 92vw)', maxHeight: '88vh', objectFit: 'contain', background: 'var(--ed-surface)', borderRadius: 'var(--ed-radius)', border: '1px solid var(--ed-border)' }}
            />
          </motion.div>,
          document.body,
        )}
      </AnimatePresence>
    </>
  );
}
