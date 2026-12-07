import assert from 'node:assert/strict';
import React, { StrictMode, act } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import * as apiModule from '../src/api';
import { App, resolveLibrarySyncMode } from '../src/App';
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

  await check('React.StrictMode double-effect mounts on #/search, #/page, and #/ops SPA transitions render without stalling', async () => {
    function createMiniDom(initialHash: string) {
      const listeners = new Map<string, Set<Function>>();
      class MiniNode {
        nodeType: number;
        nodeName: string;
        ownerDocument: any;
        parentNode: MiniNode | null = null;
        childNodes: MiniNode[] = [];
        _value = '';
        constructor(nodeType: number, nodeName: string, ownerDocument: any) {
          this.nodeType = nodeType;
          this.nodeName = nodeName;
          this.ownerDocument = ownerDocument;
        }
        get firstChild() { return this.childNodes[0] ?? null; }
        get lastChild() { return this.childNodes[this.childNodes.length - 1] ?? null; }
        get nextSibling() {
          if (!this.parentNode) return null;
          const idx = this.parentNode.childNodes.indexOf(this);
          return idx >= 0 ? (this.parentNode.childNodes[idx + 1] ?? null) : null;
        }
        get previousSibling() {
          if (!this.parentNode) return null;
          const idx = this.parentNode.childNodes.indexOf(this);
          return idx > 0 ? (this.parentNode.childNodes[idx - 1] ?? null) : null;
        }
        get nodeValue() { return this._value; }
        set nodeValue(v: string) { this._value = String(v ?? ''); }
        get textContent(): string {
          if (this.nodeType === 3 || this.nodeType === 8) return this._value;
          return this.childNodes.map((c) => c.textContent).join('');
        }
        set textContent(v: string) {
          if (this.nodeType === 3 || this.nodeType === 8) {
            this._value = String(v ?? '');
          } else {
            this.childNodes.forEach((c) => { c.parentNode = null; });
            this.childNodes = [];
            if (v) this.appendChild(new MiniNode(3, '#text', this.ownerDocument).withValue(String(v)));
          }
        }
        withValue(v: string) { this._value = v; return this; }
        appendChild(child: MiniNode) {
          if (child.nodeType === 11) {
            for (const c of [...child.childNodes]) this.appendChild(c);
            return child;
          }
          if (child.parentNode) child.parentNode.removeChild(child);
          child.parentNode = this;
          this.childNodes.push(child);
          return child;
        }
        insertBefore(child: MiniNode, ref: MiniNode | null) {
          if (!ref) return this.appendChild(child);
          if (child.nodeType === 11) {
            for (const c of [...child.childNodes]) this.insertBefore(c, ref);
            return child;
          }
          if (child.parentNode) child.parentNode.removeChild(child);
          const idx = this.childNodes.indexOf(ref);
          child.parentNode = this;
          if (idx === -1) this.childNodes.push(child);
          else this.childNodes.splice(idx, 0, child);
          return child;
        }
        removeChild(child: MiniNode) {
          const idx = this.childNodes.indexOf(child);
          if (idx >= 0) this.childNodes.splice(idx, 1);
          child.parentNode = null;
          return child;
        }
        contains(other: MiniNode | null): boolean {
          let cur = other;
          while (cur) {
            if (cur === this) return true;
            cur = cur.parentNode;
          }
          return false;
        }
      }

      class MiniElement extends MiniNode {
        tagName: string;
        namespaceURI: string;
        attributes = new Map<string, string>();
        style: Record<string, string> = {};
        dataset: Record<string, string> = {};
        value = '';
        checked = false;
        disabled = false;
        selected = false;
        defaultSelected = false;
        multiple = false;
        _listeners = new Map<string, Set<Function>>();
        constructor(tag: string, ownerDocument: any, ns = 'http://www.w3.org/1999/xhtml') {
          super(1, tag.toUpperCase(), ownerDocument);
          this.tagName = this.nodeName;
          this.namespaceURI = ns;
        }
        get options(): MiniElement[] {
          const out: MiniElement[] = [];
          const walk = (n: MiniNode) => {
            for (const c of n.childNodes) {
              if (c instanceof MiniElement) {
                if (c.tagName === 'OPTION') out.push(c);
                else walk(c);
              }
            }
          };
          walk(this);
          return out;
        }
        get className() { return this.attributes.get('class') ?? ''; }
        set className(v: string) { this.attributes.set('class', String(v ?? '')); }
        get innerHTML() { return this.textContent; }
        set innerHTML(v: string) { this.textContent = String(v ?? ''); }
        setAttribute(k: string, v: string) { this.attributes.set(k, String(v)); }
        setAttributeNS(_ns: string | null, k: string, v: string) { this.attributes.set(k, String(v)); }
        getAttribute(k: string) { return this.attributes.get(k) ?? null; }
        hasAttribute(k: string) { return this.attributes.has(k); }
        removeAttribute(k: string) { this.attributes.delete(k); }
        addEventListener(type: string, fn: Function) {
          if (!this._listeners.has(type)) this._listeners.set(type, new Set());
          this._listeners.get(type)!.add(fn);
        }
        removeEventListener(type: string, fn: Function) {
          this._listeners.get(type)?.delete(fn);
        }
        dispatchEvent() { return true; }
        focus() {}
        blur() {}
        scrollIntoView() {}
        getBoundingClientRect() { return { top: 0, left: 0, bottom: 0, right: 0, width: 0, height: 0, x: 0, y: 0, toJSON() {} }; }
        querySelector() { return null; }
        querySelectorAll() { return []; }
      }

      const doc: any = new MiniNode(9, '#document', null);
      doc.ownerDocument = null;
      doc.defaultView = null;
      doc.title = '';
      doc.activeElement = null;
      doc.documentElement = new MiniElement('html', doc);
      doc.head = new MiniElement('head', doc);
      doc.body = new MiniElement('body', doc);
      doc.documentElement.appendChild(doc.head);
      doc.documentElement.appendChild(doc.body);
      doc.createElement = (tag: string) => new MiniElement(tag, doc);
      doc.createElementNS = (ns: string, tag: string) => new MiniElement(tag, doc, ns);
      doc.createTextNode = (text: string) => new MiniNode(3, '#text', doc).withValue(String(text));
      doc.createComment = (text: string) => new MiniNode(8, '#comment', doc).withValue(String(text));
      doc.createDocumentFragment = () => new MiniNode(11, '#document-fragment', doc);
      doc.addEventListener = (type: string, fn: Function) => {
        if (!listeners.has(`doc:${type}`)) listeners.set(`doc:${type}`, new Set());
        listeners.get(`doc:${type}`)!.add(fn);
      };
      doc.removeEventListener = (type: string, fn: Function) => {
        listeners.get(`doc:${type}`)?.delete(fn);
      };
      doc.querySelector = () => null;
      doc.querySelectorAll = () => [];
      doc.getElementById = () => null;

      class MiniIFrameElement extends MiniElement {}
      class MiniInputElement extends MiniElement {}
      class MiniTextAreaElement extends MiniElement {}
      const rafHandles = new Set<ReturnType<typeof setTimeout>>();
      const win: any = {
        document: doc,
        location: { hash: initialHash, pathname: '/', search: '', href: `http://127.0.0.1:8765/${initialHash}` },
        navigator: { userAgent: 'node-test' },
        history: { replaceState() {}, pushState() {} },
        Node: MiniNode,
        Element: MiniElement,
        HTMLElement: MiniElement,
        SVGElement: MiniElement,
        HTMLIFrameElement: MiniIFrameElement,
        HTMLInputElement: MiniInputElement,
        HTMLTextAreaElement: MiniTextAreaElement,
        DocumentFragment: MiniNode,
        matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }),
        scrollTo() {},
        getComputedStyle: () => ({ getPropertyValue: () => '' }),
        requestAnimationFrame: (cb: FrameRequestCallback) => {
          const id = setTimeout(() => {
            rafHandles.delete(id);
            cb(Date.now());
          }, 16);
          id.unref?.();
          rafHandles.add(id);
          return id;
        },
        cancelAnimationFrame: (id: any) => {
          rafHandles.delete(id);
          clearTimeout(id);
        },
        addEventListener: (type: string, fn: Function) => {
          if (!listeners.has(type)) listeners.set(type, new Set());
          listeners.get(type)!.add(fn);
        },
        removeEventListener: (type: string, fn: Function) => {
          listeners.get(type)?.delete(fn);
        },
        dispatchEvent: (ev: { type: string }) => {
          for (const fn of [...(listeners.get(ev.type) ?? [])]) fn(ev);
          return true;
        },
      };
      doc.defaultView = win;
      const rootEl = new MiniElement('div', doc);
      doc.body.appendChild(rootEl);
      const dispose = () => {
        for (const id of rafHandles) clearTimeout(id);
        rafHandles.clear();
      };
      return { win, doc, rootEl, dispose };
    }

    const flush = async (ticks = 4) => {
      for (let i = 0; i < ticks; i++) {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
    };

    const prevGlobals = {
      window: (globalThis as any).window,
      document: (globalThis as any).document,
      location: (globalThis as any).location,
      addEventListener: (globalThis as any).addEventListener,
      removeEventListener: (globalThis as any).removeEventListener,
      EventSource: (globalThis as any).EventSource,
      requestAnimationFrame: (globalThis as any).requestAnimationFrame,
      cancelAnimationFrame: (globalThis as any).cancelAnimationFrame,
      Node: (globalThis as any).Node,
      Element: (globalThis as any).Element,
      HTMLElement: (globalThis as any).HTMLElement,
      SVGElement: (globalThis as any).SVGElement,
      HTMLIFrameElement: (globalThis as any).HTMLIFrameElement,
      HTMLInputElement: (globalThis as any).HTMLInputElement,
      HTMLTextAreaElement: (globalThis as any).HTMLTextAreaElement,
      IS_REACT_ACT_ENVIRONMENT: (globalThis as any).IS_REACT_ACT_ENVIRONMENT,
      fetch: globalThis.fetch,
    };

    class StubEventSource {
      listeners = new Map<string, Set<Function>>();
      addEventListener(type: string, fn: Function) {
        if (!this.listeners.has(type)) this.listeners.set(type, new Set());
        this.listeners.get(type)!.add(fn);
      }
      removeEventListener(type: string, fn: Function) {
        this.listeners.get(type)?.delete(fn);
      }
      close() {}
    }

    const fixturePage = templateSlotPage(0);
    const fixtureOps = {
      rev: 1,
      instance_id: 'strictmode-test',
      generated_at: '2026-12-07T00:00:00Z',
      summary: { templates_ready: 1, methods_total: 0, recipes_total: 0, projects_total: 0, papers_total: 0, figures_total: 0 },
      health: { lint_errors: 0, lint_warnings: 0, checked_at: '2026-12-07T00:00:00Z', git_branch: 'main', git_dirty: false },
      live_papers: [],
      recent_events: [],
      attention: [],
    };
    const fixtureSearchResponse = {
      query: 'fixture',
      total: 1,
      coverage: { pages: 1, catalog_items: 0, source_files: 0, not_downloaded: 0, unreadable: 0, excluded: 0 },
      results: [
        {
          kind: 'template',
          id: 'perf-slot-0',
          title: '性能槽位模板 0',
          page: 'templates/perf-slot-0.md',
          snippet: 'StrictMode fixture hit',
          summary: 'StrictMode fixture hit',
          why: ['标题命中'],
          asset_availability: 'available',
          evidence_state: 'pass',
          run: 'pass',
          usable: true,
        },
      ],
    };
    const fixturePageDetail = {
      path: 'templates/perf-slot-0.md',
      meta: fixturePage.meta,
      body: '# 性能槽位模板 0\n\nStrictMode 详情渲染成功。',
      raw: '---\ntitle: 性能槽位模板 0\n---\nStrictMode 详情渲染成功。',
      workflow: fixturePage.workflow,
      relations: [],
      backlinks: [],
    };

    const mountWithStrictMode = async (
      initialHash: string,
      opts: { deferLightRequests?: boolean } = {},
    ) => {
      apiModule.pageCache.clear();
      const { win, doc, rootEl, dispose } = createMiniDom(initialHash);
      (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
      (globalThis as any).window = win;
      (globalThis as any).document = doc;
      (globalThis as any).location = win.location;
      (globalThis as any).addEventListener = win.addEventListener;
      (globalThis as any).removeEventListener = win.removeEventListener;
      (globalThis as any).EventSource = StubEventSource;
      (globalThis as any).requestAnimationFrame = win.requestAnimationFrame;
      (globalThis as any).cancelAnimationFrame = win.cancelAnimationFrame;
      (globalThis as any).Node = win.Node;
      (globalThis as any).Element = win.Element;
      (globalThis as any).HTMLElement = win.HTMLElement;
      (globalThis as any).SVGElement = win.SVGElement;
      (globalThis as any).HTMLIFrameElement = win.HTMLIFrameElement;
      (globalThis as any).HTMLInputElement = win.HTMLInputElement;
      (globalThis as any).HTMLTextAreaElement = win.HTMLTextAreaElement;

      const requested: string[] = [];
      const pendingLight: Array<() => void> = [];
      globalThis.fetch = (async (input: any) => {
        const url = typeof input === 'string' ? input : String(input?.url ?? '');
        requested.push(url);
        if (url === '/api/pages?light=true') {
          if (opts.deferLightRequests) {
            await new Promise<void>((resolve) => { pendingLight.push(resolve); });
          }
          return { ok: true, json: async () => [fixturePage] };
        }
        if (url === '/api/pages') return { ok: true, json: async () => [fixturePage] };
        if (url === '/api/graph') return { ok: true, json: async () => graph };
        if (url === '/api/method-taxonomy') return { ok: true, json: async () => taxonomy };
        if (url === '/api/live/ops') return { ok: true, json: async () => fixtureOps };
        if (url.startsWith('/api/search')) return { ok: true, json: async () => fixtureSearchResponse };
        if (url.startsWith('/api/page?')) return { ok: true, json: async () => fixturePageDetail };
        return { ok: true, json: async () => ({}) };
      }) as any;

      const root = createRoot(rootEl as any);
      await act(async () => {
        root.render(
          <StrictMode>
            <App />
          </StrictMode>,
        );
        await flush();
      });

      return { win, rootEl, root, requested, pendingLight, dispose };
    };

    try {
      // 1) Direct #/search?q=fixture under React.StrictMode with Mount-1 request still in flight during cleanup
      const searchSession = await mountWithStrictMode('#/search?q=fixture', { deferLightRequests: true });
      const searchLightReqs = searchSession.requested.filter((u) => u === '/api/pages?light=true');
      assert.equal(
        searchLightReqs.length,
        2,
        `StrictMode double-effect on #/search must issue two light catalog fetches instead of blocking mount #2 (got ${searchLightReqs.length})`,
      );
      assert.equal(searchSession.pendingLight.length, 2);

      // Resolve stale mount #1 first, then active mount #2 — stale generation must not block or clear active load
      await act(async () => {
        searchSession.pendingLight[0]();
        await flush();
      });
      assert.ok(
        searchSession.rootEl.textContent.includes('正在读取目录…'),
        'stale mount #1 response must be ignored while mount #2 is still in flight',
      );
      await act(async () => {
        searchSession.pendingLight[1]();
        await flush();
      });
      assert.ok(
        !searchSession.rootEl.textContent.includes('正在读取目录…'),
        '#/search?q=fixture under StrictMode must finish loading instead of stalling',
      );
      assert.ok(
        searchSession.rootEl.textContent.includes('全库搜索') && searchSession.rootEl.textContent.includes('StrictMode fixture hit'),
        '#/search?q=fixture under StrictMode must render search heading and results',
      );
      await act(async () => { searchSession.root.unmount(); });
      searchSession.dispose();

      // 2) Direct #/page/templates/perf-slot-0.md under React.StrictMode with deferred in-flight requests
      const pageSession = await mountWithStrictMode('#/page/templates/perf-slot-0.md', { deferLightRequests: true });
      const pageLightReqs = pageSession.requested.filter((u) => u === '/api/pages?light=true');
      assert.equal(
        pageLightReqs.length,
        2,
        `StrictMode double-effect on #/page must issue two light catalog fetches instead of blocking mount #2 (got ${pageLightReqs.length})`,
      );
      await act(async () => {
        pageSession.pendingLight[0]();
        await flush();
        pageSession.pendingLight[1]();
        await flush();
      });
      assert.ok(
        !pageSession.rootEl.textContent.includes('正在读取目录…'),
        '#/page/... under StrictMode must finish loading instead of stalling',
      );
      assert.ok(
        pageSession.rootEl.textContent.includes('性能槽位模板 0'),
        '#/page/... under StrictMode must render the page title',
      );
      await act(async () => { pageSession.root.unmount(); });
      pageSession.dispose();

      // 3) Direct #/ops under StrictMode keeps zero /api/pages fetch, then SPA transitions to #/search and #/page succeed
      const opsSession = await mountWithStrictMode('#/ops', { deferLightRequests: false });
      assert.equal(
        opsSession.requested.filter((u) => u.startsWith('/api/pages')).length,
        0,
        'direct #/ops under StrictMode must not fetch /api/pages',
      );
      assert.ok(opsSession.rootEl.textContent.includes('今日指挥台'), '#/ops must render LiveOpsView');

      await act(async () => {
        opsSession.win.location.hash = '#/search?q=fixture';
        opsSession.win.dispatchEvent({ type: 'hashchange' });
        await flush();
      });
      assert.equal(
        opsSession.requested.filter((u) => u === '/api/pages?light=true').length,
        1,
        'SPA transition #/ops -> #/search?q=fixture must trigger one light catalog fetch',
      );
      assert.ok(
        !opsSession.rootEl.textContent.includes('正在读取目录…') && opsSession.rootEl.textContent.includes('全库搜索'),
        'SPA transition #/ops -> #/search?q=fixture must render search view without stalling',
      );

      await act(async () => {
        opsSession.win.location.hash = '#/page/templates/perf-slot-0.md';
        opsSession.win.dispatchEvent({ type: 'hashchange' });
        await flush();
      });
      assert.ok(
        !opsSession.rootEl.textContent.includes('正在读取目录…') && opsSession.rootEl.textContent.includes('性能槽位模板 0'),
        'SPA transition #/search -> #/page/... must render page view cleanly',
      );
      await act(async () => { opsSession.root.unmount(); });
      opsSession.dispose();
    } finally {
      Object.assign(globalThis, prevGlobals);
    }
  });

  if (failed > 0) process.exit(1);
  process.exit(0);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
