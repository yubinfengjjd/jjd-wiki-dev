import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  LiveOpsResponse,
  PageSummary,
  PaperDetail,
  PaperFigureDetail,
  PaperPanelItem,
  withCrop,
} from '../src/api';
import { Flow } from '../src/flow';
import { App } from '../src/App';
import { Gallery } from '../src/views/Gallery';
import { LiveOpsView } from '../src/views/LiveOpsView';
import { MethodsPapersView, scenarioPreconditions } from '../src/views/MethodsPapersView';
import { TemplateInspectorDrawer } from '../src/views/TemplateInspectorDrawer';
import { BeforeAfterSlider } from '../src/views/BeforeAfterSlider';
import { PaperDetailSection } from '../src/views/PapersView';
import { createHelloTracker, extractDeltaEffects, mergeLivePapers, mergeOps, mergePagesInPlace } from '../src/liveSync';

const graph = { nodes: [], links: [] };
const TAXONOMY = { total: 0, domains: [], purposes: [], unclassified: [] };

const dataOf = (pages: PageSummary[], extra: Record<string, unknown> = {}) =>
  ({
    pages,
    hiddenPages: [],
    graph,
    flow: new Flow(graph),
    taxonomy: TAXONOMY,
    env: { titles: new Map(pages.map((p) => [p.path, p.meta.title])), hiddenSources: new Set() },
    reload: async () => {},
    removePageLocally: () => {},
    ...extra,
  }) as any;

const tplPage = (
  id: string,
  title: string,
  opts: {
    craft_tier?: 'gold' | 'standard' | 'legacy';
    style_tier?: 'default' | 'variant';
    journal_style?: string;
    interfaces?: string[];
    chart?: string;
  } = {},
): PageSummary => ({
  path: `templates/${id}.md`,
  craft_tier: opts.craft_tier,
  style_tier: opts.style_tier,
  journal_style: opts.journal_style,
  interfaces: opts.interfaces,
  meta: {
    type: 'template',
    id,
    title,
    status: 'ready',
    language: 'r',
    tags: ['single-cell'],
    favorite: false,
    panels: [],
    chart_types: [opts.chart ?? 'umap'],
    primary_method: 'cell-type-annotation',
    style_tier: opts.style_tier,
    journal_style: opts.journal_style,
    craft_tier: opts.craft_tier,
    interfaces: opts.interfaces,
  },
  preview: {
    url: `/files/wiki/templates/${id}/preview.png`,
    kind: 'replay',
    label: '模板回放',
  },
  workflow: { stage: 'complete', queue: null, label: '可用', reason: '', templates: [] },
});

const OPS: LiveOpsResponse = {
  rev: 15,
  generated_at: '2026-03-08T10:00:00',
  counts: {
    templates_total: 50,
    templates_gold: 41,
    templates_standard: 9,
    templates_legacy: 0,
    templates_defaults: 36,
    methods_families: 25,
    methods_impls: 60,
    methods_verified_impls: 55,
    interfaces: 40,
    scenarios: 11,
    projects: 3,
    galleries: 5,
    papers_replicated: 1,
  },
  live_papers: [
    {
      paper_id: 'PMC13788201',
      title: 'Stromal microenvironment reshapes TNBC',
      journal: 'npj Precision Oncology',
      year: 2026,
      doi: '10.1038/example',
      workflow_id: 'breast-cancer-stromal-tme-workflow',
      stage: 'ready',
      stage_number: 8,
      revision: 15,
      gates: {
        plan: { passed: true, status: 'approved' },
        deps: { passed: true, status: 'installed' },
        visual: { passed: true, status: 'pass', passed_count: 12, total_count: 12 },
        mark_ready: { passed: false, status: 'pending', reasons: ['等待最终核验'] },
      },
      todo_checklist: Array.from({ length: 9 }, (_, i) => ({
        id: `step-${i + 1}`,
        stage: i + 1,
        label: `阶段 ${i + 1}`,
        status: i < 8 ? 'done' : 'pending',
        reason: '',
      })),
      stale_reasons: [],
      updated_at: '2026-03-08T09:59:00',
      featured_figures: [
        {
          slug: 'fig01',
          label: 'Fig. 1',
          replica_url: '/files/gallery/wf/figures/fig01_replica.png',
          side_by_side_url: '/files/gallery/wf/figures/fig01_side_by_side.png',
        },
      ],
    },
  ],
  health: {
    git: {
      available: true,
      branch: 'feat/item76',
      local_head: 'abc1234',
      short_head: 'abc1234',
      remote_head: 'abc1234',
      ahead: 0,
      behind: 0,
      dirty_count: 2,
      synced: true,
    },
    lint: { ok: true, error_count: 0, warning_count: 0, sample: [] },
    computed_at: '2026-03-08T10:00:00',
  },
};

const panelItem = (overrides: Partial<PaperPanelItem> = {}): PaperPanelItem => ({
  panel_key: 'fig01_a',
  figure_slug: 'fig01',
  figure: 'Fig. 1',
  panel_letter: 'a',
  panel: 'a',
  evidence_tier: 'local_recompute',
  is_excluded: false,
  description: '复刻 panel a',
  note: '',
  script_path: 'figures/fig01/panel_a.R',
  script_available: true,
  code_url: null,
  input_tables: ['expr_matrix'],
  methods: [],
  template_id: null,
  template: null,
  extra_templates: [],
  ...overrides,
});

const DETAIL: PaperDetail = {
  workflow_id: 'breast-cancer-stromal-tme-workflow',
  title: 'Stromal TME replication',
  summary: '',
  paper_id: 'PMC13788201',
  doi: '10.1038/example',
  journal: 'npj Precision Oncology',
  year: 2026,
  license: 'CC-BY',
  upstream_repo: 'https://example.com/repo',
  upstream_commit: 'abc',
  workflow_page: 'methods/stromal-tme.md',
  project_page: null,
  gallery_entry: 'wf',
  cover_url: null,
  excluded_wet_lab: [],
  stats: {
    figures: 2,
    panels: 2,
    original_table: 0,
    local_recompute: 1,
    proxy: 0,
    excluded_wet_lab: 0,
    excluded_schematic: 1,
    excluded_imaging: 0,
    excluded_external_cohort: 0,
    excluded_total: 1,
    computed: 1,
    templates: 0,
  },
  receipts_summary: { present: true, generated_at: null, count: 2 },
  runtime: null,
  figures: [
    {
      slug: 'fig01',
      label: 'Fig. 1',
      caption: '',
      is_supplementary: false,
      declared_panels: ['a'],
      replica_url: '/files/gallery/wf/figures/fig01_replica.png',
      side_by_side_url: '/files/gallery/wf/figures/fig01_side_by_side.png',
      replica_px: [1000, 800],
      side_by_side_px: [2000, 800],
      visual_review: 'pass',
      panels: [panelItem()],
    } as PaperFigureDetail,
    {
      slug: 'fig02',
      label: 'Fig. S2',
      caption: '',
      is_supplementary: true,
      declared_panels: ['b'],
      replica_url: null,
      side_by_side_url: null,
      replica_px: [],
      side_by_side_px: [],
      visual_review: '',
      manifest_only: true,
      panels: [
        panelItem({
          panel_key: 'fig02_b',
          figure_slug: 'fig02',
          figure: 'Fig. S2',
          panel_letter: 'b',
          panel: 'b',
          evidence_tier: 'excluded_schematic',
          is_excluded: true,
          script_path: '',
          script_available: false,
        }),
      ],
    } as PaperFigureDetail,
  ],
  notes: [
    { name: 'fig01_notes.md', title: 'Fig 1 披露笔记', figure_slug: 'fig01', size: 2048 },
  ],
};

let failed = 0;
async function check(name: string, fn: () => void | Promise<void>) {
  try {
    await fn();
    console.log(`PASS ${name}`);
  } catch (error: any) {
    failed++;
    console.error(`FAIL ${name}\n${error.stack}`);
  }
}

async function main() {
  await check('App shell renders exactly the 3 editorial screens and zero zombie nav', () => {
    (globalThis as any).location = { hash: '#/ops' };
    const html = renderToStaticMarkup(<App />);
    for (const label of ['今日指挥台', '精品图库', '方法与论文库']) {
      assert.ok(html.includes(label), `nav missing ${label}`);
    }
    for (const zombie of ['FigureYa', '历史配方', '资料与检索', '多路决策沙盘', '决策沙盘']) {
      assert.ok(!html.includes(zombie), `zombie link still present: ${zombie}`);
    }
    assert.ok(html.includes('#/ops') && html.includes('#/gallery') && html.includes('#/methods'));
    assert.ok(html.includes('⌘K'), 'Spotlight ⌘K trigger preserved');
    assert.ok(html.includes('ed-sync-pill'), 'SSE sync pill rendered');
  });

  await check('LiveOpsView renders hairline metric strip, PMC13788201 state machine and vault health', () => {
    const html = renderToStaticMarkup(<LiveOpsView data={dataOf([], { ops: OPS })} />);
    assert.ok(html.includes('ed-kpi-strip'), 'KPI strip container');
    assert.ok(html.includes('精品模板') && html.includes('纯计算方法'));
    assert.ok(html.includes('41 Gold'), 'gold template count visible');
    assert.ok(html.includes('55 已验证实现'), 'verified impl count visible');
    // Live paper state machine
    assert.ok(html.includes('PMC13788201'), 'paper id rendered');
    assert.ok(html.includes('Stage 8/8'), 'stage badge');
    for (const gate of ['Gate 1 计划审批', 'Gate 2 环境依赖', 'Gate 3 视觉复审', 'Gate 4 发布核验']) {
      assert.ok(html.includes(gate), `gate pill ${gate}`);
    }
    assert.ok(html.includes('12/12'), 'visual gate count');
    assert.ok(html.includes('ed-step-seg'), '9-step track segments');
    assert.ok(html.includes('进入 1:1 交互对照画廊'), 'primary CTA');
    assert.ok(html.includes('#/papers/breast-cancer-stromal-tme-workflow'), 'paper deep link');
    // Vault health strip
    assert.ok(html.includes('feat/item76'), 'git branch');
    assert.ok(html.includes('abc1234'), 'short head');
    assert.ok(html.includes('0 Errors'), 'lint status');
    assert.ok(html.includes('rev #15'), 'live revision');
  });

  await check('Gallery renders gold filter, craft badge, w=360 thumbs; inspector drawer renders commands and capsules', () => {
    const gold = tplPage('tpl-gold', '单细胞 UMAP 金标准', {
      craft_tier: 'gold',
      style_tier: 'default',
      journal_style: 'Standard',
      interfaces: ['expr-matrix'],
    });
    const base = tplPage('tpl-base', '常规气泡图', { craft_tier: 'standard', chart: 'dotplot' });
    const html = renderToStaticMarkup(<Gallery data={dataOf([gold, base])} />);
    assert.ok(html.includes('★ 铁律 7 Gold'), 'gold filter pill');
    assert.ok(html.includes('基础底座'), 'base filter pill');
    assert.ok(html.includes('槽位默认'), 'default filter pill');
    assert.ok(html.includes('★ GOLD'), 'gold craft badge on card');
    assert.ok(html.includes('/files/wiki/templates/tpl-gold/preview.png?w=360'), 'w=360 thumbnails');
    assert.ok(html.includes('expr-matrix'), 'interface capsule on card');

    const drawerHtml = renderToStaticMarkup(
      <TemplateInspectorDrawer
        target={{ path: gold.path, meta: gold.meta as any, interfaces: gold.interfaces }}
        onClose={() => {}}
        onRequestDelete={() => {}}
      />,
    );
    assert.ok(drawerHtml.includes('rwiki use tpl-gold'), 'rwiki use command');
    assert.ok(drawerHtml.includes('请使用知识库模板 tpl-gold'), 'CEO-JJD prompt');
    assert.ok(drawerHtml.includes('顶刊级成图'), 'prompt quality target');
    assert.ok(drawerHtml.includes('expr-matrix'), 'interface capsules in drawer');
    assert.ok(drawerHtml.includes('删除模版'), 'delete action in drawer');
    assert.ok(drawerHtml.includes('打开工作台'), 'studio action in drawer');
    assert.ok(drawerHtml.includes('完整详情页'), 'detail action in drawer');
  });

  await check('BeforeAfterSlider renders clip-path overlay, role=slider, and crop URLs', () => {
    const sbs = '/files/gallery/wf/figures/fig01_side_by_side.png';
    assert.equal(withCrop(sbs, 'left'), `${sbs}?crop=left`);
    assert.equal(withCrop(sbs, 'right'), `${sbs}?crop=right`);

    const html = renderToStaticMarkup(
      <BeforeAfterSlider originalUrl={withCrop(sbs, 'left')!} replicaUrl={withCrop(sbs, 'right')!} alt="Fig 1" />,
    );
    assert.ok(html.includes('clip-path:inset('), 'GPU clip-path overlay');
    assert.ok(html.includes('role="slider"'), 'accessible slider handle');
    assert.ok(html.includes('aria-valuemin="0"') && html.includes('aria-valuemax="100"'), 'slider bounds');
    assert.ok(html.includes('crop=left'), 'original crop URL');
    assert.ok(html.includes('crop=right'), 'replica crop URL');
    assert.ok(html.includes('ba-ruler'), 'external top ruler bar outside canvas');
    assert.ok(!html.includes('ba-label'), 'no overlapping labels inside image canvas');
    assert.ok(html.includes('原图 ORIGINAL') && html.includes('50%') && html.includes('复刻 REPLICA'), 'ruler labels and percent');
  });

  await check('Gallery hides 绘图代码 button when codePages is empty and shows it when non-empty', () => {
    const gold = tplPage('tpl-gold', '单细胞 UMAP 金标准', { craft_tier: 'gold' });
    const htmlEmpty = renderToStaticMarkup(<Gallery data={dataOf([gold])} />);
    assert.ok(!htmlEmpty.includes('绘图代码 (0)'), 'empty code shelf button must be hidden');
    assert.ok(!htmlEmpty.includes('绘图代码'), 'no code shelf button when count=0');

    const techMethod: PageSummary = {
      path: 'methods/plot-helper.md',
      meta: {
        type: 'method',
        id: 'plot-helper',
        title: '配色助手',
        status: 'ready',
        method_kind: 'technical',
        summary: 'helper',
        tags: [],
        favorite: false,
        inputs: [],
        outputs: [],
        source: { kind: 'written' },
        license: 'MIT',
        cite: [],
        code_roles: ['visualization'],
        implementations: [{ id: 'native-route', title: '配色绘制', language: 'R', entrypoint: 'code/plot.R:run', dependencies: ['ggplot2'] }],
      } as any,
    };
    const htmlWithCode = renderToStaticMarkup(<Gallery data={dataOf([gold, techMethod])} />);
    assert.ok(htmlWithCode.includes('绘图代码 (1)'), 'code shelf button shown when non-empty');
  });

  await check('scenarioPreconditions scopes strictly to matched method steps (not whole scenario)', () => {
    const scen: PageSummary = {
      path: 'scenarios/s-ml.md',
      preconditions: ['P1', 'P2', 'UNRELATED_1', 'UNRELATED_2'],
      preconditions_by_method: {
        'binary-ml-benchmark': ['P1', 'P2'],
        'other-method': ['UNRELATED_1', 'UNRELATED_2'],
      },
      meta: {
        type: 'scenario',
        id: 's-ml',
        title: 'ML 基准场景',
        picks: ['methods/binary-ml-benchmark', 'methods/other-method'],
        preconditions: ['P1', 'P2', 'UNRELATED_1', 'UNRELATED_2'],
      },
    };
    const hub = { id: 'binary-ml-benchmark', path: 'methods/binary-ml-benchmark.md' } as any;
    const redlines = scenarioPreconditions(hub, [scen]);
    assert.deepEqual(
      redlines.map((r) => r.text),
      ['P1', 'P2'],
      'must only include method-matched step preconditions',
    );
  });

  await check('SSE atomic batch_delta merges upserts + deletes and marks methods/scenarios for silent Hub refresh', () => {
    const m1: PageSummary = {
      path: 'methods/m-one.md',
      meta: {
        type: 'method',
        id: 'm-one',
        title: '旧标题',
        status: 'ready',
        method_kind: 'analysis',
        summary: 'old',
        tags: [],
        favorite: false,
        inputs: [],
        outputs: [],
        source: { kind: 'written' },
        license: 'MIT',
        cite: [],
        implementations: [],
      } as any,
    };
    const t1 = tplPage('tpl-del', '待删模板');
    const m1Updated: PageSummary = { ...m1, meta: { ...m1.meta, title: '新标题' } as any };

    const effects = extractDeltaEffects({
      rev: 8,
      instance_id: 'a1b2c3d4',
      kind: 'batch_delta',
      paths: ['methods/m-one.md', 'templates/tpl-del.md'],
      pages: [m1Updated],
      deleted_paths: ['templates/tpl-del.md'],
    });
    assert.equal(effects.upsertedPages.length, 1);
    assert.deepEqual(effects.deletedPaths, ['templates/tpl-del.md']);
    assert.equal(effects.shouldResync, false);

    const merged = mergePagesInPlace([m1, t1], effects.upsertedPages, effects.deletedPaths);
    assert.equal(merged.pages.length, 1);
    assert.equal(merged.pages[0].meta.title, '新标题');
    assert.equal(merged.affectsMethodsHub, true);

    const resyncEffects = extractDeltaEffects({ rev: 1, instance_id: 'newinst1', kind: 'resync', paths: [] });
    assert.equal(resyncEffects.shouldResync, true);

    const mpHtml = renderToStaticMarkup(<MethodsPapersView data={dataOf([m1Updated])} section="methods" />);
    assert.ok(mpHtml.includes('新标题'), 'MethodsPapersView renders updated method title');
  });

  await check('health_update without live_papers and compact paper patch preserve full fields without crashing LiveOpsView', () => {
    // 1) Pure health_update omits live_papers completely -> existing full papers stay untouched
    const healthOnly = mergeOps(
      OPS,
      {
        rev: 16,
        counts: OPS.counts,
        health: { ...OPS.health, computed_at: '2026-11-28T15:25:00Z' },
      },
      16,
    );
    assert.equal(healthOnly.needsFullOps, false);
    assert.equal(healthOnly.ops?.live_papers.length, 1);
    assert.equal(healthOnly.ops?.live_papers[0].todo_checklist.length, 9);
    assert.deepEqual(healthOnly.ops?.live_papers[0].stale_reasons, []);
    const html1 = renderToStaticMarkup(<LiveOpsView data={dataOf([], { ops: healthOnly.ops })} />);
    assert.ok(html1.includes('PMC13788201') && html1.includes('ed-step-seg'));

    // 2) Compact live_papers patch (missing todo_checklist & stale_reasons) for existing paper preserves rich fields
    const compactExisting = mergeOps(
      OPS,
      {
        rev: 17,
        counts: OPS.counts,
        live_papers: [
          {
            paper_id: 'PMC13788201',
            title: 'Stromal microenvironment reshapes TNBC',
            stage: 'ready',
            stage_number: 8,
            revision: 16,
            updated_at: '2026-11-28T15:26:00Z',
          } as any,
        ],
      },
      17,
    );
    assert.equal(compactExisting.needsFullOps, false);
    assert.equal(compactExisting.ops?.live_papers[0].revision, 16);
    assert.equal(compactExisting.ops?.live_papers[0].todo_checklist.length, 9);
    assert.deepEqual(compactExisting.ops?.live_papers[0].stale_reasons, []);
    const html2 = renderToStaticMarkup(<LiveOpsView data={dataOf([], { ops: compactExisting.ops })} />);
    assert.ok(html2.includes('rev #16') && html2.includes('ed-step-seg'));

    // 3) Compact patch for a brand-new paper missing rich fields triggers needsFullOps & never crashes LiveOpsView
    const compactNew = mergeLivePapers(OPS.live_papers, [
      { paper_id: 'PMC999999', title: 'New Paper', stage: 'fetch', stage_number: 2, revision: 1, updated_at: '' },
    ]);
    assert.equal(compactNew.needsFullOps, true);
    assert.deepEqual(compactNew.papers[0].stale_reasons, []);
    assert.deepEqual(compactNew.papers[0].todo_checklist, []);
    const html3 = renderToStaticMarkup(
      <LiveOpsView data={dataOf([], { ops: { ...OPS, live_papers: compactNew.papers } })} />,
    );
    assert.ok(html3.includes('PMC999999'));
  });

  await check('hello reconnect without prior cursor triggers resync; with cursor on same instance skips duplicate resync', () => {
    const tracker = createHelloTracker();
    // 1) Initial hello (rev: 1, no id:) -> no resync
    assert.equal(tracker.onHello({ instance_id: 'instA', rev: 1 }), false);
    // 2) Disconnected before receiving any cursor delta; reconnect to same instance (rev: 4) -> must resync
    assert.equal(tracker.onHello({ instance_id: 'instA', rev: 4 }), true);
    // 3) Receive cursor-bearing batch_delta -> cursor established; same-instance reconnect hello must NOT duplicate resync
    tracker.onCursorFrame('instA:5');
    assert.equal(tracker.onHello({ instance_id: 'instA', rev: 6 }), false);
    // 4) Server restart (new instance_id) -> must resync again
    assert.equal(tracker.onHello({ instance_id: 'instB', rev: 1 }), true);
  });

  await check('PapersView renders notes disclosure strip and keeps receipt & manifest-only honesty', () => {
    const html = renderToStaticMarkup(<PaperDetailSection detail={DETAIL} />);
    assert.ok(html.includes('披露笔记'), 'notes disclosure strip');
    assert.ok(html.includes('Fig 1 披露笔记'), 'note pill title');
    assert.ok(html.includes('本图披露笔记'), 'contextual note button for current figure');
    assert.ok(html.includes('已记录 2 条 Panel 收据'), 'receipt summary preserved');
    assert.ok(html.includes('仅清单排除'), 'manifest-only honesty tag preserved');
    // Interactive split slider is the default when side_by_side exists
    assert.ok(html.includes('拖拽对比'), 'slider view mode');
    assert.ok(html.includes('clip-path:inset('), 'slider overlay in stage');
    assert.ok(html.includes('crop=left'), 'cropped original in stage');
    assert.ok(html.includes('1:1 复刻大图') && html.includes('原图并排对照'), 'view toggles preserved');
  });

  if (failed > 0) process.exit(1);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
