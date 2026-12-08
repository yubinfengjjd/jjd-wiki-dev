import { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { motion } from 'motion/react';
import {
  api,
  InterfaceMeta,
  isItem,
  ItemMeta,
  MethodHubCard,
  MethodHubsResponse,
  MethodMeta,
  PageSummary,
  ScenarioMeta,
} from '../api';
import type { AppData } from '../App';
import { CodeDialog } from '../CodeViewer';
import { pageLink } from '../nav';
import {
  buildFallbackMethodHub,
  CANONICAL_DATA_DOMAINS,
  dataDomainGroups,
  domainLabel,
  filterAnalysisMethods,
  parseMethodQuery,
  verifiedImplementations,
} from '../methods';
import { PapersView } from './PapersView';

const MP_SPRING = { type: 'spring', stiffness: 440, damping: 34, mass: 0.75 } as const;

const scenarioPagesCache = new WeakMap<PageSummary[], PageSummary[]>();

function scenarioPagesOf(pages: PageSummary[]): PageSummary[] {
  let scenarios = scenarioPagesCache.get(pages);
  if (!scenarios) {
    scenarios = pages.filter((page) => page.meta.type === 'scenario');
    scenarioPagesCache.set(pages, scenarios);
  }
  return scenarios;
}

/** Step-scoped scientific redlines for one method: match strictly by step method_id / methods / templates. */
export function scenarioPreconditions(hub: MethodHubCard, pages: PageSummary[]): { title: string; text: string }[] {
  const out: { title: string; text: string }[] = [];
  const seen = new Set<string>();
  const pushUnique = (title: string, text: string) => {
    const key = `${title}::${text}`;
    if (seen.has(key)) return;
    seen.add(key);
    out.push({ title, text });
  };
  const norm = (raw: string) => raw.trim().replace(/^methods\//, '').replace(/\.md$/, '');
  for (const page of scenarioPagesOf(pages)) {
    const meta = page.meta as ScenarioMeta;
    if (page.preconditions_by_method) {
      const matched = page.preconditions_by_method[hub.id] ?? [];
      for (const text of matched) pushUnique(meta.title, text);
      continue;
    }
    const steps = Array.isArray(meta.steps) ? meta.steps : [];
    if (steps.length > 0) {
      for (const step of steps) {
        const stepPre = Array.isArray(step.preconditions) ? step.preconditions : [];
        if (!stepPre.length) continue;
        const hit =
          (typeof step.method_id === 'string' && norm(step.method_id) === hub.id) ||
          (Array.isArray(step.methods) && step.methods.some((m) => norm(m) === hub.id)) ||
          (Array.isArray(step.templates) && step.templates.some((t) => t.startsWith('methods/') && norm(t) === hub.id));
        if (hit) {
          for (const text of stepPre) pushUnique(meta.title, text);
        }
      }
    } else {
      const refs = new Set([`methods/${hub.id}`, `methods/${hub.id}.md`, hub.id, hub.path]);
      const hits = (meta.picks ?? []).some((pick) => refs.has(typeof pick === 'string' ? pick : pick.id));
      if (hits) {
        for (const text of (page.preconditions ?? meta.preconditions ?? [])) pushUnique(meta.title, text);
      }
    }
  }
  return out;
}

function MethodFamilyCard({ hub, data, metaByPath }: {
  hub: MethodHubCard;
  data: AppData;
  metaByPath: Map<string, PageSummary>;
}) {
  const [codeOpen, setCodeOpen] = useState(false);
  const verified = verifiedImplementations({ implementations: hub.implementations } as MethodMeta, hub.implementation_status);
  const defaultImpl = hub.implementations.find((i) => i.impl_tier === 'default');
  const languages = [...new Set(hub.implementations.map((i) => i.language?.trim()).filter(Boolean) as string[])];
  const modalities = [...new Set(hub.implementations.map((i) => i.modality?.trim()).filter(Boolean) as string[])];
  const redlines = useMemo(() => scenarioPreconditions(hub, data.pages), [hub, data.pages]);
  const page = metaByPath.get(hub.path);
  const codeMeta = page && isItem(page.meta) ? page.meta : null;
  const pulse = data.recentPaths?.has(hub.path) ?? false;

  return (
    <article className={`ed-card method-hub-card${pulse ? ' live-updated-pulse' : ''}`} style={{ padding: '16px 18px' }}>
      <div className="method-hub-head">
        <div className="method-hub-badges">
          {hub.data_domains.map((slug, idx) => (
            <span key={slug} className="domain-pill">
              {hub.data_domain_labels[idx] || domainLabel(slug, data.taxonomy)}
            </span>
          ))}
          {hub.purposes.slice(0, 3).map((purpose) => (
            <span key={purpose} className="purpose-pill">{purpose}</span>
          ))}
        </div>
        <span className={`impl-status-pill ${verified.length > 0 ? 'verified' : 'unverified'}`}>
          {verified.length > 0 ? `${verified.length}/${hub.implementations.length} 已验证` : '暂无已验证实现'}
        </span>
      </div>

      <h3 className="method-hub-title" style={{ fontFamily: 'var(--font-serif)' }}>
        <a {...pageLink(hub.path)}>{hub.title}</a>
      </h3>
      <p className="method-hub-summary small">{hub.summary || '分析理论与下游出图入口。'}</p>

      <div className="method-impl-capsules" aria-label="实现分支与数据模态">
        {defaultImpl && (
          <span className="ed-impl-default" title={`默认实现分支：${defaultImpl.title}（${defaultImpl.language}）`}>
            ★ default · {defaultImpl.title}
          </span>
        )}
        {languages.map((lang) => <span key={lang} className={`lang-pill lang-${lang.toLowerCase()}`}>{lang}</span>)}
        {modalities.map((mod) => <span key={mod} className="modality-pill">{mod}</span>)}
      </div>

      {redlines.length > 0 && (
        <div className="ed-redline-capsules" aria-label="科学红线提示">
          {redlines.slice(0, 2).map((line, i) => (
            <span key={i} className="ed-redline-pill" title={`${line.title}：${line.text}`}>
              ⚠ {line.text}
            </span>
          ))}
          {redlines.length > 2 && (
            <span
              className="ed-redline-pill"
              title={redlines.slice(2).map((l) => `${l.title}：${l.text}`).join('\n')}
            >
              +{redlines.length - 2} 条红线
            </span>
          )}
        </div>
      )}

      <div className="method-object-flow" aria-label="输入与输出对象契约">
        <div className="object-flow-side">
          <span className="object-flow-label">输入</span>
          {hub.inputs.length > 0 ? (
            <div className="object-pill-row">
              {hub.inputs.map((slug) => (
                <a key={slug} className="object-pill" {...pageLink(`interfaces/${slug}.md`)}>
                  <code>{slug}</code>
                </a>
              ))}
            </div>
          ) : (
            <span className="object-pill text-only">{hub.data_contract?.input || '上游分析对象'}</span>
          )}
        </div>
        <span className="object-flow-arrow" aria-hidden="true">→</span>
        <div className="object-flow-side">
          <span className="object-flow-label">输出</span>
          {hub.outputs.length > 0 ? (
            <div className="object-pill-row">
              {hub.outputs.map((slug) => (
                <a key={slug} className="object-pill out" {...pageLink(`interfaces/${slug}.md`)}>
                  <code>{slug}</code>
                </a>
              ))}
            </div>
          ) : (
            <span className="object-pill out text-only">{hub.data_contract?.output || '结构化分析结果表'}</span>
          )}
        </div>
      </div>

      <footer className="method-hub-foot">
        <div className="method-hub-stats small muted">
          {codeMeta && (
            <button type="button" className="ed-btn small" onClick={() => setCodeOpen(true)} aria-haspopup="dialog">
              查看验证代码
            </button>
          )}
        </div>
        <a className="ed-btn primary small" {...pageLink(hub.path)}>进入方法详情</a>
      </footer>

      {codeOpen && codeMeta && <CodeDialog meta={codeMeta as ItemMeta} onClose={() => setCodeOpen(false)} />}
    </article>
  );
}

function MethodsLibrary({ data, query }: { data: AppData; query: string }) {
  const initial = parseMethodQuery(query);
  const [domain, setDomain] = useState(initial.domain);
  const [search, setSearch] = useState(initial.q);
  const [showInterfaces, setShowInterfaces] = useState(true);
  const deferredSearch = useDeferredValue(search);

  const [hubsState, setHubsState] = useState<{ key: string; data: MethodHubsResponse } | null>(null);
  const [hubsError, setHubsError] = useState('');
  const abortRef = useRef<AbortController | null>(null);
  const mutationRevision = data.mutationRevision ?? 0;
  const reqKey = `${domain}|${deferredSearch.trim()}`;

  useEffect(() => {
    if (typeof fetch !== 'function') return;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const key = reqKey;
    setHubsError('');
    api.methodHubs({ domain, q: deferredSearch.trim() }, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted && res && Array.isArray(res.methods)) {
          setHubsState({ key, data: res });
        }
      })
      .catch((err: Error) => {
        if (!ctrl.signal.aborted) {
          setHubsState((prev) => (prev?.key === key ? prev : null));
          setHubsError(err.message);
        }
      });
    return () => ctrl.abort();
  }, [reqKey, domain, deferredSearch, mutationRevision]);

  const matched = hubsState?.key === reqKey ? hubsState.data : null;
  const taxonomy = matched?.taxonomy ?? data.taxonomy;
  const domainGroups = useMemo(
    () => matched?.data_domains?.length ? matched.data_domains : dataDomainGroups(taxonomy, data.pages),
    [matched, taxonomy, data.pages],
  );

  const fallbackPages = useMemo(
    () => filterAnalysisMethods(data.pages, taxonomy, { domain, purpose: '', q: deferredSearch }),
    [data.pages, taxonomy, domain, deferredSearch],
  );

  const hubCards: MethodHubCard[] = useMemo(() => {
    if (matched) return matched.methods;
    return fallbackPages.map((page) => buildFallbackMethodHub(page, data.pages, data.graph, data.flow));
  }, [matched, fallbackPages, data.pages, data.graph, data.flow]);

  const interfaces = useMemo(
    () => data.pages.filter((p): p is PageSummary<InterfaceMeta> => p.meta.type === 'interface'),
    [data.pages],
  );
  const metaByPath = useMemo(() => new Map(data.pages.map((p) => [p.path, p])), [data.pages]);
  const domainCounts = useMemo(() => new Map(domainGroups.map((d) => [d.value, d.count])), [domainGroups]);
  const totalCount = matched?.total ?? fallbackPages.length;

  return (
    <>
      <div className="ed-card ed-filter-bar" role="toolbar" aria-label="方法筛选">
        <div role="tablist" aria-label="九大数据域" style={{ display: 'inline-flex', gap: 2, flexWrap: 'wrap' }}>
          <button
            type="button"
            className={`ed-seg${!domain ? ' active' : ''}`}
            aria-pressed={!domain}
            onClick={() => setDomain('')}
          >
            {!domain && <motion.span className="ed-seg-pill" layoutId="ed-mp-domain" transition={MP_SPRING} />}
            全部域 ({totalCount})
          </button>
          {CANONICAL_DATA_DOMAINS.map(([slug, label]) => {
            const count = domainCounts.get(slug) ?? 0;
            const active = domain === slug;
            return (
              <button
                key={slug}
                type="button"
                className={`ed-seg${active ? ' active' : ''}`}
                aria-pressed={active}
                onClick={() => setDomain(active ? '' : slug)}
              >
                {active && <motion.span className="ed-seg-pill" layoutId="ed-mp-domain" transition={MP_SPRING} />}
                {domainLabel(slug, taxonomy) !== slug ? domainLabel(slug, taxonomy) : label} ({count})
              </button>
            );
          })}
        </div>
        <span className="ed-filter-sep" aria-hidden="true" />
        <button
          type="button"
          className={`ed-seg${showInterfaces ? ' active' : ''}`}
          aria-pressed={showInterfaces}
          onClick={() => setShowInterfaces((v) => !v)}
        >
          标准数据接口速查 ({interfaces.length})
        </button>
        <input
          className="ed-search"
          type="search"
          placeholder="即时检索方法、实现、接口或关键词…"
          aria-label="搜索方法"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <span className="ed-result-count" role="status">
          共 <strong>{hubCards.length}</strong> 个方法家族
        </span>
      </div>

      {hubsError && (
        <p className="notice error" role="alert">方法库接口暂不可用（{hubsError}），当前展示本地目录快照。</p>
      )}

      {hubCards.length === 0 ? (
        <p className="notice">没有符合当前筛选的方法家族，试试清空域或关键词。</p>
      ) : (
        <div className="method-hub-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(430px, 1fr))', gap: 'var(--ed-gutter)', alignItems: 'stretch' }}>
          {hubCards.map((hub) => (
            <MethodFamilyCard key={hub.id} hub={hub} data={data} metaByPath={metaByPath} />
          ))}
        </div>
      )}

      {showInterfaces && (
        <section className="ed-iface-section" aria-label="标准数据接口速查">
          <h2>标准数据接口速查（{interfaces.length}）</h2>
          <div className="ed-iface-grid">
            {interfaces.map((page) => (
              <a key={page.path} className="ed-iface-card" {...pageLink(page.path)}>
                <span className="iface-slug">{page.meta.slug}</span>
                <span className="iface-title">{page.meta.title}</span>
                <span className="iface-cols">{Object.keys(page.meta.columns ?? {}).length} 列</span>
              </a>
            ))}
          </div>
        </section>
      )}
    </>
  );
}

export function MethodsPapersView({ data, query = '', section, workflowId = '' }: {
  data: AppData;
  query?: string;
  section: 'methods' | 'papers';
  workflowId?: string;
}) {
  return (
    <section className="ed-view" aria-label="方法与论文库">
      <header className="ed-header">
        <div>
          <h1>方法与论文库</h1>
          <p className="ed-header-note">
            {section === 'methods'
              ? '纯计算方法家族、标准数据接口契约与科学红线一览'
              : '标杆论文 1:1 复刻画册与逐 Panel 独立脚本'}
          </p>
        </div>
        <div className="ed-header-actions">
          <nav className="ed-mp-switch" aria-label="方法与论文库分栏">
            <a href="#/methods" className={`ed-seg${section === 'methods' ? ' active' : ''}`}>
              {section === 'methods' && (
                <motion.span className="ed-seg-pill" layoutId="ed-mp-section" transition={MP_SPRING} />
              )}
              纯计算方法与接口
            </a>
            <a href="#/papers" className={`ed-seg${section === 'papers' ? ' active' : ''}`}>
              {section === 'papers' && (
                <motion.span className="ed-seg-pill" layoutId="ed-mp-section" transition={MP_SPRING} />
              )}
              标杆论文复刻画册
            </a>
          </nav>
        </div>
      </header>

      {section === 'papers'
        ? <PapersView workflowId={workflowId} data={data} />
        : <MethodsLibrary data={data} query={query} />}
    </section>
  );
}
