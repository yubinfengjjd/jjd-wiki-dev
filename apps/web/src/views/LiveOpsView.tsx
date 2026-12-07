import { useMemo } from 'react';
import {
  isItem,
  LiveOpsCounts,
  LiveOpsResponse,
  LivePaperGate,
  LivePaperState,
  PageSummary,
  paperHref,
  withThumbWidth,
} from '../api';
import type { AppData } from '../App';

/** `/api/live/ops` may lag the page listing; counts fall back to `data.pages` until it answers. */
function fallbackCounts(pages: PageSummary[]): LiveOpsCounts {
  const live = pages.filter((p) => !isItem(p.meta) || p.meta.status !== 'archived');
  const templates = live.filter((p) => p.meta.type === 'template');
  const methods = live.filter((p) => p.meta.type === 'method' && p.meta.method_kind === 'analysis');
  const impls = methods.flatMap((p) => p.meta.type === 'method' ? (p.meta.implementations ?? []) : []);
  const verified = methods.flatMap((p) => p.implementation_status ?? []).filter((s) => s.state === 'verified');
  const tierOf = (p: PageSummary) => p.craft_tier ?? (p.meta.type === 'template' ? p.meta.craft_tier : undefined);
  return {
    templates_total: templates.length,
    templates_gold: templates.filter((p) => tierOf(p) === 'gold').length,
    templates_standard: templates.filter((p) => tierOf(p) === 'standard' || !tierOf(p)).length,
    templates_legacy: templates.filter((p) => tierOf(p) === 'legacy').length,
    templates_defaults: templates.filter((p) => (p.style_tier ?? (p.meta.type === 'template' ? p.meta.style_tier : undefined)) === 'default').length,
    methods_families: methods.length,
    methods_impls: impls.length,
    methods_verified_impls: verified.length,
    interfaces: live.filter((p) => p.meta.type === 'interface').length,
    scenarios: live.filter((p) => p.meta.type === 'scenario').length,
    projects: live.filter((p) => p.meta.type === 'project' && !(p.path.split('/').pop() ?? '').startsWith('_')).length,
    galleries: live.filter((p) => p.meta.type === 'layout').length,
    papers_replicated: 0,
  };
}

const GATE_ORDER = [
  ['plan', 'Gate 1 计划审批'],
  ['deps', 'Gate 2 环境依赖'],
  ['visual', 'Gate 3 视觉复审'],
  ['mark_ready', 'Gate 4 发布核验'],
] as const;

function gateLabel(key: string, gate: LivePaperGate | undefined): string {
  const base = GATE_ORDER.find(([k]) => k === key)?.[1] ?? key;
  if (key === 'visual' && gate && typeof gate.passed_count === 'number' && typeof gate.total_count === 'number') {
    return `${base} ${gate.passed_count}/${gate.total_count}`;
  }
  return base;
}

function stageTone(paper: LivePaperState): 'ready' | 'pending' | 'blocked' {
  const staleReasons = Array.isArray(paper.stale_reasons) ? paper.stale_reasons : [];
  const checklist = Array.isArray(paper.todo_checklist) ? paper.todo_checklist : [];
  if (staleReasons.length > 0 || checklist.some((t) => t.status === 'blocked')) return 'blocked';
  return paper.stage === 'ready' || paper.stage === 'published' ? 'ready' : 'pending';
}

function LivePaperCard({ paper }: { paper: LivePaperState }) {
  const tone = stageTone(paper);
  const staleReasons = Array.isArray(paper.stale_reasons) ? paper.stale_reasons : [];
  const steps = (Array.isArray(paper.todo_checklist) ? paper.todo_checklist : []).slice(0, 9);
  const current = steps.find((t) => t.status === 'pending') ?? steps.find((t) => t.status === 'blocked');
  const doneCount = steps.filter((t) => t.status === 'done').length;
  const figures = (paper.featured_figures ?? []).slice(0, 3);
  const metaBits = [paper.journal, paper.year, paper.doi ? `DOI ${paper.doi}` : '', `rev #${paper.revision}`]
    .filter(Boolean)
    .join(' · ');
  const target = paper.workflow_id ?? paper.paper_id;

  return (
    <article className="ed-card ed-paper-card" aria-label={`进行中的论文复刻 ${paper.paper_id}`}>
      <header className="ed-paper-head">
        <div>
          <h2 className="ed-paper-title">{paper.title}</h2>
          <p className="ed-paper-meta">
            <code>{paper.paper_id}</code>{metaBits && ` · ${metaBits}`}
          </p>
        </div>
        <span className={`ed-stage-badge ${tone}`}>
          Stage {paper.stage_number}/8 · {paper.stage}
        </span>
      </header>

      <div className="ed-gate-strip" role="group" aria-label="四道发布门禁">
        {GATE_ORDER.map(([key]) => {
          const gate = paper.gates?.[key];
          const state = gate ? (gate.passed ? 'passed' : 'failed') : '';
          const title = gate?.reasons?.length ? gate.reasons.join('；') : gate?.status ?? '未评估';
          return (
            <span key={key} className={`ed-gate-pill ${state}`} title={title}>
              {gateLabel(key, gate)}
            </span>
          );
        })}
      </div>

      {steps.length > 0 && (
        <>
          <div className="ed-step-track" role="list" aria-label="九步推进轨道">
            {steps.map((step) => (
              <span
                key={step.id}
                role="listitem"
                className={`ed-step-seg ${step.status}`}
                title={`${step.stage}. ${step.label} — ${step.status}${step.reason ? `（${step.reason}）` : ''}`}
              />
            ))}
          </div>
          <div className="ed-step-labels">
            <span>{doneCount}/{steps.length} 步完成</span>
            {current && <span className="current">当前里程碑：{current.label}</span>}
          </div>
        </>
      )}

      {staleReasons.length > 0 && (
        <p className="ed-redline" role="alert">
          <strong>红线提醒：</strong>{staleReasons.join('；')}
        </p>
      )}

      {figures.length > 0 && (
        <div className="ed-fig-strip">
          {figures.map((fig) => {
            const src = withThumbWidth(fig.replica_url ?? fig.side_by_side_url, 480) ?? fig.replica_url ?? fig.side_by_side_url;
            return (
              <a key={fig.slug} className="ed-fig-plate" href={paperHref(target)} title={`${fig.label} — 进入 1:1 对照画廊`}>
                <span className="ed-fig-stage">
                  {src ? <img src={src} alt={fig.label} loading="lazy" decoding="async" /> : <span className="preview-empty">暂无预览</span>}
                </span>
                <span className="ed-fig-cap">{fig.label}</span>
              </a>
            );
          })}
        </div>
      )}

      {paper.workflow_id && (
        <div className="ed-paper-actions">
          <a className="ed-btn primary" href={paperHref(target)}>进入 1:1 交互对照画廊 →</a>
        </div>
      )}
    </article>
  );
}

function VaultHealth({ ops, rev, status, onRefresh }: {
  ops: LiveOpsResponse | null;
  rev: number;
  status: 'live' | 'connecting' | 'offline';
  onRefresh?: () => void;
}) {
  const git = ops?.health?.git;
  const lint = ops?.health?.lint;
  const computed = ops?.health?.computed_at ?? ops?.generated_at ?? '';
  const syncLabel = { live: '实时通道已连接', connecting: '实时通道连接中', offline: '实时通道离线' }[status];

  return (
    <div className="ed-health-grid">
      <section className="ed-card ed-health-card" aria-label="Git 云端同步状态">
        <h2>Git 云端同步状态</h2>
        <div className="ed-health-rows">
          <div className="ed-health-row">
            <span className="k">分支</span>
            <span className="v"><code>{git?.branch ?? '—'}</code></span>
          </div>
          <div className="ed-health-row">
            <span className="k">提交</span>
            <span className="v"><code>{git?.short_head ?? '—'}</code></span>
          </div>
          <div className="ed-health-row">
            <span className="k">领先 / 落后</span>
            <span className="v">{git ? `${git.ahead} / ${git.behind}` : '—'}</span>
          </div>
          <div className="ed-health-row">
            <span className="k">未提交改动</span>
            <span className="v">{git ? `${git.dirty_count} 个文件` : '—'}</span>
          </div>
          <div className="ed-health-row">
            <span className="k">同步状态</span>
            <span className="v">
              {git ? (
                <span className={`ed-health-badge ${git.synced ? 'ok' : 'warn'}`}>
                  {git.synced ? '已与远端同步' : '待推送 / 拉取'}
                </span>
              ) : '—'}
            </span>
          </div>
        </div>
        <p className="ed-health-foot">{computed ? `健康快照：${computed}` : '等待 /api/live/ops 健康快照接入。'}</p>
      </section>

      <section className="ed-card ed-health-card" aria-label="知识库 Lint 体检与实时通道">
        <h2>知识库 Lint 体检与实时通道</h2>
        <div className="ed-health-rows">
          <div className="ed-health-row">
            <span className="k">体检结果</span>
            <span className="v">
              {lint ? (
                <span className={`ed-health-badge ${lint.ok ? 'ok' : 'bad'}`}>
                  {lint.error_count} Errors · {lint.warning_count} Warnings
                </span>
              ) : '—'}
            </span>
          </div>
          <div className="ed-health-row">
            <span className="k">实时修订</span>
            <span className="v">rev #{rev}</span>
          </div>
          <div className="ed-health-row">
            <span className="k">同步通道</span>
            <span className="v">{syncLabel}</span>
          </div>
        </div>
        {lint && lint.sample.length > 0 && (
          <ul className="ed-health-samples">
            {lint.sample.slice(0, 3).map((s) => <li key={s}>{s}</li>)}
          </ul>
        )}
        <p className="ed-health-foot">
          {onRefresh && <button type="button" className="ed-link" onClick={onRefresh} style={{ background: 'none', border: 'none', padding: 0, borderBottom: '1px solid var(--ed-control)', cursor: 'pointer', fontFamily: 'inherit' }}>立即核对 →</button>}
        </p>
      </section>
    </div>
  );
}

export function LiveOpsView({ data }: { data: AppData }) {
  const ops = data.ops ?? null;
  const counts = useMemo(() => ops?.counts ?? fallbackCounts(data.pages), [ops, data.pages]);
  const rev = ops?.rev ?? 0;
  const sortedPapers = useMemo(() => {
    const list = [...(ops?.live_papers ?? [])];
    list.sort((a, b) => {
      const aFeat = (a.featured_figures?.length ?? 0) > 0 ? 1 : 0;
      const bFeat = (b.featured_figures?.length ?? 0) > 0 ? 1 : 0;
      if (aFeat !== bFeat) return bFeat - aFeat;
      const aReady = a.stage === 'ready' || a.stage === 'published' ? 1 : 0;
      const bReady = b.stage === 'ready' || b.stage === 'published' ? 1 : 0;
      if (aReady !== bReady) return bReady - aReady;
      if ((b.stage_number ?? 0) !== (a.stage_number ?? 0)) return (b.stage_number ?? 0) - (a.stage_number ?? 0);
      if ((b.revision ?? 0) !== (a.revision ?? 0)) return (b.revision ?? 0) - (a.revision ?? 0);
      return String(b.updated_at ?? '').localeCompare(String(a.updated_at ?? ''));
    });
    return list;
  }, [ops?.live_papers]);

  const primaryPapers = useMemo(() => {
    const active = sortedPapers.filter(
      (p) => (p.featured_figures?.length ?? 0) > 0 || p.stage === 'ready' || p.stage === 'published' || (p.revision ?? 0) > 0,
    );
    return active.length > 0 ? active : sortedPapers.slice(0, 1);
  }, [sortedPapers]);

  const secondaryPapers = useMemo(() => {
    const primaryIds = new Set(primaryPapers.map((p) => p.paper_id));
    return sortedPapers.filter((p) => !primaryIds.has(p.paper_id));
  }, [sortedPapers, primaryPapers]);

  const kpis = [
    {
      label: '精品模板',
      value: counts.templates_total,
      sub: `${counts.templates_gold} Gold · ${counts.templates_standard} 底座 · ${counts.templates_defaults} 默认`,
      goldFrom: 0,
      href: '#/gallery',
    },
    {
      label: '纯计算方法',
      value: counts.methods_families,
      sub: `${counts.methods_verified_impls} 已验证实现`,
      goldFrom: -1,
      href: '#/methods',
    },
    {
      label: '标准接口与场景',
      value: counts.interfaces,
      sub: `${counts.scenarios} 场景 · ${counts.projects} 课题`,
      goldFrom: -1,
      href: '#/methods?section=interfaces',
    },
    {
      label: '标杆复刻论文',
      value: counts.papers_replicated || primaryPapers.length,
      sub: `${counts.galleries} 画廊`,
      goldFrom: -1,
      href: '#/papers',
    },
  ];

  return (
    <section className="ed-view" aria-label="今日指挥台">
      <header className="ed-header">
        <div>
          <h1>今日指挥台</h1>
          <p className="ed-header-note">
            知识库已就绪 · {primaryPapers.length > 0 ? `${primaryPapers.length} 篇标杆论文就绪，共追踪 ${sortedPapers.length} 个文献工作区` : '当前无进行中的复刻流水线'}
          </p>
        </div>
        <div className="ed-header-actions">
          <a className="ed-btn" href="#/gallery">打开精品图库 →</a>
        </div>
      </header>

      <div className="ed-kpi-strip" role="group" aria-label="知识库核心指标">
        {kpis.map((kpi) => (
          <a key={kpi.label} className="ed-kpi" href={kpi.href}>
            <span className="kpi-label">{kpi.label}</span>
            <span className="kpi-value">{kpi.value}</span>
            <span className="kpi-sub">
              {kpi.goldFrom === 0
                ? <><span className="kpi-gold">{counts.templates_gold} Gold</span>{` · ${counts.templates_standard} 底座 · ${counts.templates_defaults} 默认`}</>
                : kpi.sub}
            </span>
          </a>
        ))}
      </div>

      {primaryPapers.map((paper) => <LivePaperCard key={paper.paper_id} paper={paper} />)}
      {sortedPapers.length === 0 && (
        <article className="ed-card ed-paper-card">
          <header className="ed-paper-head">
            <div>
              <h2 className="ed-paper-title">论文复刻流水线</h2>
              <p className="ed-paper-meta">实时状态机将由 /api/live/ops 推送；当前快照未包含进行中的复刻。</p>
            </div>
            <span className="ed-stage-badge pending">待机</span>
          </header>
          <div className="ed-paper-actions">
            <a className="ed-btn" href="#/papers">检阅已完成复刻画册 →</a>
          </div>
        </article>
      )}

      <VaultHealth ops={ops} rev={rev} status={ops ? 'live' : 'connecting'} onRefresh={() => void data.reload()} />

      {secondaryPapers.length > 0 && (
        <details className="ed-card ed-secondary-papers">
          <summary className="ed-secondary-summary">
            <span>其他历史 / 待启动文献工作区（{secondaryPapers.length}）</span>
            <span className="ed-secondary-hint">展开查看各工作区当前阶段</span>
          </summary>
          <div className="ed-secondary-list">
            {secondaryPapers.map((paper) => (
              <div key={paper.paper_id} className="ed-secondary-row">
                <div className="ed-secondary-main">
                  <code>{paper.paper_id}</code>
                  <span className="ed-secondary-title">{paper.title}</span>
                </div>
                <span className={`ed-stage-badge ${stageTone(paper)}`}>
                  Stage {paper.stage_number}/8 · {paper.stage}
                </span>
              </div>
            ))}
          </div>
        </details>
      )}
    </section>
  );
}
