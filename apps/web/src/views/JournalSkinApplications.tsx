import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  api,
  paperHref,
  TemplateApplicationsResponse,
  TemplateSkinApplication,
} from '../api';

interface JournalSkinApplicationsProps {
  templateId: string;
  compact?: boolean;
  onNavigate?: () => void;
}

function errorText(error: unknown): string {
  if (error instanceof DOMException && error.name === 'AbortError') return '';
  return error instanceof Error ? error.message : String(error);
}

export function JournalSkinApplications({ templateId, compact = false, onNavigate }: JournalSkinApplicationsProps) {
  const [data, setData] = useState<TemplateApplicationsResponse | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!templateId || typeof fetch !== 'function') {
      setData(null);
      setError('');
      setLoading(false);
      return;
    }
    const ctrl = new AbortController();
    let active = true;
    setData(null);
    setError('');
    setLoading(true);
    api.templateApplications(templateId, ctrl.signal).then(
      (payload) => {
        if (!active || ctrl.signal.aborted) return;
        setData(payload);
        setLoading(false);
      },
      (err: unknown) => {
        if (!active || ctrl.signal.aborted) return;
        setError(errorText(err) || '期刊原皮肤应用加载失败');
        setLoading(false);
      },
    );
    return () => {
      active = false;
      ctrl.abort();
    };
  }, [templateId]);

  const count = data?.count ?? data?.applications?.length ?? 0;
  return (
    <section className={`journal-skin-apps${compact ? ' compact' : ''}`} aria-label="期刊原皮肤应用">
      <div className="journal-skin-head">
        <div>
          <h3>{data ? `期刊原皮肤应用（${count}）` : '期刊原皮肤应用'}</h3>
          <p className="small muted">同一骨架在真实复刻论文中的原刊皮肤、裁剪位置与配套令牌。</p>
        </div>
      </div>
      {loading && <p className="journal-skin-status small">正在按需载入真实论文面板应用…</p>}
      {!!error && <p className="notice error small" role="alert">{error}</p>}
      {!loading && !error && data && (
        <JournalSkinApplicationsView data={data} compact={compact} onNavigate={onNavigate} />
      )}
    </section>
  );
}

export function JournalSkinApplicationsView({ data, compact = false, onNavigate }: {
  data: TemplateApplicationsResponse;
  compact?: boolean;
  onNavigate?: () => void;
}) {
  const applications = data.applications ?? [];
  if (!applications.length) {
    return <p className="journal-skin-empty small muted">尚未记录真实论文面板应用。模板仍可通过演示数据验证图独立检查。</p>;
  }
  return (
    <div className={`journal-skin-grid${compact ? ' compact' : ''}`}>
      {applications.map((app) => (
        <SkinApplicationCard
          key={`${app.workflow_id}:${app.panel_key}`}
          app={app}
          compact={compact}
          onNavigate={onNavigate}
        />
      ))}
    </div>
  );
}

export function SkinApplicationCard({ app, compact = false, onNavigate, defaultSourceOpen = false }: {
  app: TemplateSkinApplication;
  compact?: boolean;
  onNavigate?: () => void;
  defaultSourceOpen?: boolean;
}) {
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [sourceOpen, setSourceOpen] = useState(defaultSourceOpen);
  const imageUrl = app.preview_url ?? app.figure_url;
  const hasCrop = Array.isArray(app.bbox) && app.bbox.length === 4 && !!app.preview_url;
  const hasSource = !!(app.script_url || (app.theme_tokens_urls ?? []).length);
  const href = paperHref(app.workflow_id);
  const summary = (app.skin_summary || '').trim() || app.description || '未记录皮肤摘要。';

  useEffect(() => {
    if (!lightboxOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setLightboxOpen(false);
      }
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [lightboxOpen]);

  const image = imageUrl ? (
    <img
      src={imageUrl}
      alt={`${app.paper_title} ${app.figure} Panel ${app.panel_letter}`}
      loading="lazy"
      decoding="async"
    />
  ) : null;

  return (
    <>
      <article className={`journal-skin-card${compact ? ' compact' : ''}`}>
        <div className="journal-skin-visual">
          {imageUrl && app.figure_url ? (
            <button type="button" className="journal-skin-image-button" onClick={() => setLightboxOpen(true)} title="打开高分辨率整图">
              {image}
              <span className={`journal-skin-locator${hasCrop ? ' cropped' : ''}`}>
                {hasCrop ? '原刊单格裁剪' : `整图定位 · ${app.figure}${app.panel_letter}`}
              </span>
            </button>
          ) : imageUrl ? (
            <div className="journal-skin-image-button static">
              {image}
              <span className={`journal-skin-locator${hasCrop ? ' cropped' : ''}`}>
                {hasCrop ? '原刊单格裁剪' : `整图定位 · ${app.figure}${app.panel_letter}`}
              </span>
            </div>
          ) : (
            <div className="journal-skin-noimage">此面板暂未配置画廊预览图像。</div>
          )}
        </div>

        <div className="journal-skin-meta">
          <div className="journal-skin-kicker">
            <span>{app.journal || '未记录期刊'}</span>
            {app.year && <span>{app.year}</span>}
            {app.template_disposition && <span className={`skin-disposition ${app.template_disposition}`}>{app.template_disposition}</span>}
          </div>
          <h4>{app.paper_title}</h4>
          <p className="small muted">{app.figure} · Panel {app.panel_letter}</p>
          <p className="journal-skin-summary">{summary}</p>
          <div className="journal-skin-actions">
            <a className="ed-btn small" href={href} onClick={onNavigate}>查看论文复刻详情</a>
            {app.notes_url && <a className="ghost-link small" href={app.notes_url} target="_blank" rel="noreferrer">面板笔记</a>}
          </div>
          {hasSource ? (
            <div className="skin-source-toggle-wrap">
              <button
                type="button"
                className="ed-btn small skin-source-toggle"
                aria-expanded={sourceOpen}
                onClick={() => setSourceOpen((open) => !open)}
              >
                {sourceOpen ? '收起原皮肤代码' : '查看原皮肤代码'}
              </button>
              {sourceOpen && <SkinSourceDrawer app={app} />}
            </div>
          ) : (
            <p className="small muted">未注册可读取的面板源码。</p>
          )}
        </div>
      </article>

      {lightboxOpen && app.figure_url && createPortal(
        <div
          className="journal-skin-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={`${app.paper_title} 高清整图`}
          onClick={(event) => {
            if (event.target === event.currentTarget) setLightboxOpen(false);
          }}
        >
          <figure className="journal-skin-lightbox-frame">
            <img src={app.figure_url} alt={`${app.paper_title} ${app.figure} 高清整图`} />
            <figcaption>
              <span>{app.journal} {app.year ?? ''} · {app.figure} · Panel {app.panel_letter}</span>
              <a href={href} onClick={() => { setLightboxOpen(false); onNavigate?.(); }}>进入论文复刻详情</a>
            </figcaption>
          </figure>
        </div>,
        document.body,
      )}
    </>
  );
}

function useTextResource(url: string | null) {
  const cacheRef = useRef<Record<string, { text: string; error: string; loading: boolean }>>({});
  const pendingRef = useRef(new Set<string>());
  const [, setVersion] = useState(0);

  useEffect(() => {
    if (!url || typeof fetch !== 'function') return;
    const cached = cacheRef.current[url];
    if ((cached && !cached.loading) || pendingRef.current.has(url)) return;
    const ctrl = new AbortController();
    let active = true;
    pendingRef.current.add(url);
    cacheRef.current[url] = { text: cached?.text ?? '', error: '', loading: true };
    setVersion((version) => version + 1);
    fetch(url, { signal: ctrl.signal })
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.text();
      })
      .then(
        (text) => {
          pendingRef.current.delete(url);
          if (!active || ctrl.signal.aborted) return;
          cacheRef.current[url] = { text, error: '', loading: false };
          setVersion((version) => version + 1);
        },
        (err: unknown) => {
          pendingRef.current.delete(url);
          if (!active || ctrl.signal.aborted) return;
          cacheRef.current[url] = { text: '', error: errorText(err) || '源码读取失败', loading: false };
          setVersion((version) => version + 1);
        },
      );
    return () => {
      active = false;
      pendingRef.current.delete(url);
      ctrl.abort();
    };
  }, [url]);

  const resource = url ? cacheRef.current[url] : undefined;
  return {
    text: resource?.text ?? '',
    error: resource?.error ?? '',
    loading: !!url && (resource?.loading ?? true),
  };
}

function useCopyFeedback(): [string | null, (key: string, text: string) => void] {
  const [copied, setCopied] = useState<string | null>(null);
  const copy = (key: string, text: string) => {
    if (!text) return;
    void navigator.clipboard?.writeText(text).then(
      () => {
        setCopied(key);
        setTimeout(() => setCopied((value) => (value === key ? null : value)), 1600);
      },
      () => setCopied(`fail-${key}`),
    );
  };
  return [copied, copy];
}

function SkinTokenCodeBlock({
  token,
  index,
  total,
  copied,
  onCopy,
}: {
  token: { url: string; path: string };
  index: number;
  total: number;
  copied: string | null;
  onCopy: (key: string, text: string) => void;
}) {
  const resource = useTextResource(token.url);
  const resourceLabel = resource.loading ? '正在载入…' : resource.error || resource.text || '暂无文本内容。';
  const copyKey = `tokens-${index}`;
  const basename = token.path.split('/').pop() || token.path;

  return (
    <div className="skin-token-block" data-token-order={index + 1}>
      <div className="skin-source-toolbar">
        <div className="skin-token-title">
          {total > 1 && <span className="skin-token-order">#{index + 1} · {basename}</span>}
          <code>{token.path}</code>
        </div>
        <button type="button" className="ed-btn small" disabled={!resource.text} onClick={() => onCopy(copyKey, resource.text)}>
          {copied === copyKey ? '已复制' : '复制主题令牌'}
        </button>
      </div>
      <pre className="skin-source-code"><code>{resourceLabel}</code></pre>
    </div>
  );
}

export function SkinSourceDrawer({ app }: { app: TemplateSkinApplication }) {
  const tokenPairs = useMemo(
    () => (app.theme_tokens_urls ?? []).map((url, index) => ({
      url,
      path: app.theme_tokens_paths?.[index] ?? url,
    })),
    [app.theme_tokens_paths, app.theme_tokens_urls],
  );
  const [tab, setTab] = useState<'panel' | 'tokens'>(app.script_url ? 'panel' : 'tokens');
  const [copied, copy] = useCopyFeedback();
  const panelResource = useTextResource(tab === 'panel' ? app.script_url : null);
  const panelLabel = panelResource.loading ? '正在载入…' : panelResource.error || panelResource.text || '暂无文本内容。';

  return (
    <div className="skin-source-drawer">
      <div className="skin-source-tabs" role="tablist" aria-label="原皮肤代码来源">
        {app.script_url && (
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'panel'}
            className={`skin-source-tab${tab === 'panel' ? ' active' : ''}`}
            onClick={() => setTab('panel')}
          >
            面板完整源码
          </button>
        )}
        {tokenPairs.length > 0 && (
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'tokens'}
            className={`skin-source-tab${tab === 'tokens' ? ' active' : ''}`}
            onClick={() => setTab('tokens')}
          >
            {tokenPairs.length > 1 ? `配套主题令牌（${tokenPairs.length}）` : '配套主题令牌'}
          </button>
        )}
      </div>

      {tab === 'panel' ? (
        <div className="skin-source-pane" role="tabpanel">
          <div className="skin-source-toolbar">
            <code>{app.script_path ?? '未记录脚本路径'}</code>
            <button type="button" className="ed-btn small" disabled={!panelResource.text} onClick={() => copy('panel', panelResource.text)}>
              {copied === 'panel' ? '已复制' : '复制源码'}
            </button>
          </div>
          <pre className="skin-source-code"><code>{panelLabel}</code></pre>
        </div>
      ) : (
        <div className="skin-source-pane" role="tabpanel">
          {tokenPairs.length > 1 && (
            <p className="skin-token-chain small muted">
              按执行载入顺序：{tokenPairs.map((token, idx) => `${idx + 1}. ${token.path.split('/').pop()}`).join(' → ')}
            </p>
          )}
          <div className="skin-token-stack">
            {tokenPairs.map((token, index) => (
              <SkinTokenCodeBlock
                key={token.url}
                token={token}
                index={index}
                total={tokenPairs.length}
                copied={copied}
                onCopy={copy}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
