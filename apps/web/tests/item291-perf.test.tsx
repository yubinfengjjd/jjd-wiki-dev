import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import * as apiModule from '../src/api';
import { resolveLibrarySyncMode } from '../src/App';
import { Flow } from '../src/flow';
import { parseRoute } from '../src/route';
import { Gallery } from '../src/views/Gallery';
import { PaperDetailSection, PaperListSection } from '../src/views/PapersView';
import { SpotlightPalette } from '../src/SpotlightPalette';

const graph = { nodes: [], links: [] };
const taxonomy = { total: 0, domains: [], purposes: [], unclassified: [] };

const dataOf = (pages: any[], extra: Record<string, unknown> = {}) =>
  ({
    pages,
    hiddenPages: [],
    graph,
    flow: new Flow(graph),
    taxonomy,
    env: { titles: new Map(pages.map((p) => [p.path, p.meta.title])), hiddenSources: new Set() },
    reload: async () => {},
    removePageLocally: () => {},
    ...extra,
  }) as any;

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

const paperFixture = () => ({
  workflow_id: 'perf-paper-workflow',
  title: '性能回归论文复刻',
  summary: 'frontend performance fixture',
  paper_id: 'PMC-PERF-1',
  doi: '10.0000/perf',
  journal: 'Perf Journal',
  year: 2026,
  license: 'CC-BY',
  upstream_repo: 'https://example.com/repo',
  workflow_page: 'methods/perf-paper-workflow.md',
  project_page: null,
  gallery_entry: 'perf-gallery',
  cover_url: '/files/gallery/perf-gallery/figures/fig01_replica.png',
  figure_count: 1,
  has_receipts: false,
  stats: {
    figures: 1,
    panels: 1,
    original_table: 0,
    local_recompute: 1,
    proxy: 0,
    excluded_wet_lab: 0,
    excluded_schematic: 0,
    excluded_imaging: 0,
    excluded_external_cohort: 0,
    excluded_total: 0,
    computed: 1,
    templates: 0,
  },
});

const detailFixture = () => ({
  ...paperFixture(),
  upstream_commit: 'abc123',
  excluded_wet_lab: [],
  receipts_summary: { present: false, generated_at: null, count: 0 },
  runtime: null,
  figures: [
    {
      slug: 'fig01',
      label: 'Fig. 1',
      caption: 'performance figure',
      is_supplementary: false,
      declared_panels: ['A'],
      replica_url: '/files/gallery/perf-gallery/figures/fig01_replica.png',
      side_by_side_url: '/files/gallery/perf-gallery/figures/fig01_side_by_side.png',
      replica_px: [1200, 800],
      side_by_side_px: [2400, 800],
      visual_review: 'pass',
      panels: [],
    },
  ],
  notes: [],
});

const templateSlotPage = (index: number) => ({
  path: `templates/perf-slot-${index}.md`,
  meta: {
    type: 'template',
    id: `perf-slot-${index}`,
    title: `性能槽位模板 ${index}`,
    status: 'ready',
    language: 'r',
    tags: [],
    favorite: false,
    panels: [],
    chart_types: ['umap'],
    primary_method: `m-${index}`,
    style_tier: 'variant',
    journal_style: 'Standard',
  },
  preview: {
    url: `/files/wiki/templates/perf-slot-${index}/preview.png`,
    kind: 'replay',
    label: '模板回放',
  },
  workflow: { stage: 'complete', queue: null, label: '可用', reason: '', templates: [] },
});

async function main() {
  await check('PaperListSection and PaperDetailSection use thumbnail-sized stage images', () => {
    const listHtml = renderToStaticMarkup(<PaperListSection papers={[paperFixture() as any]} />);
    const cover = '/files/gallery/perf-gallery/figures/fig01_replica.png';
    assert.ok(listHtml.includes(`${cover}?w=600`), 'paper cover must use the 600px thumbnail derivative');
    assert.ok(!listHtml.includes(`${cover}"`), 'paper cover must not render the raw full-resolution PNG');

    const detailHtml = renderToStaticMarkup(<PaperDetailSection detail={detailFixture() as any} />);
    const sideBySide = '/files/gallery/perf-gallery/figures/fig01_side_by_side.png';
    assert.ok(detailHtml.includes(`${sideBySide}?w=1600&amp;crop=left`), 'inline slider original must use the 1600px cropped derivative');
    assert.ok(detailHtml.includes(`${sideBySide}?w=1600&amp;crop=right`), 'inline slider replica must use the 1600px cropped derivative');
  });

  await check('Gallery slot mode paginates to 24 cards instead of rendering every slot', () => {
    const pages = Array.from({ length: 30 }, (_, index) => templateSlotPage(index));
    const html = renderToStaticMarkup(<Gallery data={dataOf(pages)} />);
    const cardCount = (html.match(/<article class="plate-card"/g) ?? []).length;
    assert.equal(cardCount, 24, 'default slot mode must render exactly one 24-card page');
    assert.ok(html.includes('加载更多槽位'), 'slot mode must render its own load-more control');
    assert.ok(html.includes('剩余 6 个'), 'load-more control must report the six hidden slots');
    assert.ok(!html.includes('性能槽位模板 29'), 'the final slot must stay off the first page');
  });

  await check('loadLibraryDirect skips the light prefetch while loadLibrary preserves it', async () => {
    const loadLibraryDirect = (apiModule as any).loadLibraryDirect;
    assert.equal(typeof loadLibraryDirect, 'function', 'loadLibraryDirect must be exported');

    const requested: string[] = [];
    globalThis.fetch = (async (url: string) => {
      requested.push(url);
      if (url === '/api/pages' || url === '/api/pages?light=true') return { ok: true, json: async () => [] };
      if (url === '/api/graph') return { ok: true, json: async () => ({ nodes: [], links: [] }) };
      if (url === '/api/method-taxonomy') return { ok: true, json: async () => taxonomy };
      return { ok: true, json: async () => ({}) };
    }) as any;

    const seen: string[] = [];
    const directResult = await loadLibraryDirect({
      pages: () => seen.push('pages'),
      graph: () => seen.push('graph'),
      taxonomy: () => seen.push('taxonomy'),
      error: () => seen.push('error'),
    });
    assert.equal(directResult, true);
    assert.deepEqual(requested, ['/api/pages', '/api/graph', '/api/method-taxonomy']);
    assert.ok(!requested.includes('/api/pages?light=true'), 'direct hydration must never request the light listing');
    assert.ok(seen.includes('pages') && seen.includes('graph') && seen.includes('taxonomy'));
    assert.ok(!seen.includes('error'));

    requested.length = 0;
    await apiModule.loadLibrary({ pages: () => {}, graph: () => {}, taxonomy: () => {} });
    assert.equal(requested[0], '/api/pages?light=true', 'existing staged loadLibrary contract must remain unchanged');
  });

  await check('SpotlightPalette closed render does no item work and stays empty', () => {
    const explosivePages = [
      {
        path: 'templates/closed-must-not-read.md',
        get meta() {
          throw new Error('closed Spotlight must not inspect pages');
        },
      },
    ] as any;
    let thrown = '';
    let html = '';
    try {
      html = renderToStaticMarkup(
        <SpotlightPalette open={false} onClose={() => {}} pages={explosivePages} onReload={() => {}} />,
      );
    } catch (error: any) {
      thrown = error.message;
    }
    assert.equal(thrown, '', 'closed Spotlight must not inspect page metadata');
    assert.equal(html, '', 'closed Spotlight must render empty');
  });

  await check('SPA transitions from #/ops to #/search and #/page trigger library load instead of stalling', () => {
    // 1) Initial #/ops keeps deferred zero-library-storm behavior
    const opsRoute = parseRoute('#/ops');
    assert.equal(
      resolveLibrarySyncMode({
        view: opsRoute.view,
        isOpsRoute: true,
        hasPages: false,
        hydrated: false,
        hydrating: false,
        lightLoading: false,
        spotlightOpen: false,
        opsFailed: false,
      }),
      'none',
      'direct #/ops load must not trigger full library fetch storm',
    );

    // 2) Navigating #/ops -> #/search?q=umap with pages still null MUST trigger light listing load
    const searchRoute = parseRoute('#/search?q=umap');
    assert.equal(searchRoute.view, 'search');
    assert.equal(
      resolveLibrarySyncMode({
        view: searchRoute.view,
        isOpsRoute: false,
        hasPages: false,
        hydrated: false,
        hydrating: false,
        lightLoading: false,
        spotlightOpen: false,
        opsFailed: false,
      }),
      'light',
      'transitioning #/ops -> #/search?q=... must trigger directory load instead of sticking on loading',
    );

    // 3) Navigating #/ops -> #/page/templates/foo.md with pages still null MUST trigger light listing load
    const pageRoute = parseRoute('#/page/templates/foo.md');
    assert.equal(pageRoute.view, 'page');
    assert.equal(
      resolveLibrarySyncMode({
        view: pageRoute.view,
        isOpsRoute: false,
        hasPages: false,
        hydrated: false,
        hydrating: false,
        lightLoading: false,
        spotlightOpen: false,
        opsFailed: false,
      }),
      'light',
      'transitioning #/ops -> #/page/... must trigger directory load instead of sticking on loading',
    );

    // 4) Once light listing already populated pages, staying on #/page does not duplicate fetch
    assert.equal(
      resolveLibrarySyncMode({
        view: pageRoute.view,
        isOpsRoute: false,
        hasPages: true,
        hydrated: false,
        hydrating: false,
        lightLoading: false,
        spotlightOpen: false,
        opsFailed: false,
      }),
      'none',
    );

    // 5) Switching afterwards to #/gallery upgrades to full hydration
    const galleryRoute = parseRoute('#/gallery');
    assert.equal(
      resolveLibrarySyncMode({
        view: galleryRoute.view,
        isOpsRoute: false,
        hasPages: true,
        hydrated: false,
        hydrating: false,
        lightLoading: false,
        spotlightOpen: false,
        opsFailed: false,
      }),
      'full',
    );
  });

  if (failed > 0) process.exit(1);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
