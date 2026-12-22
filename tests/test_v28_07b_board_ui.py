"""Wave 28.7B (Board 2.0) focused tests.

Covers:
  * ``_board/base_slices.py`` additive Board 2.0 metadata (scoped channels, semantic kinds,
    side huddles, zero-token reactions) derived from live columns/tables without duplicating
    schema DDL and without breaking message-watermark caching;
  * the bundled Desktop Mission Control Board SSR contract for mentions/cc badges,
    expandable thread/huddle pills, ack/eyes/approved/veto/hold reactions, Posted/Delivered/
    Acted delivery badges, scoped channel tabs, discovery_alert highlighting, handoff/contract
    cards, concise/technical log toggle, /swarm wrap control, EN/AR labels and keyboard a11y.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _kit import load

bus = load("bus")
board_state = load("board_state")

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR
BOARD_SRC = REPO_ROOT / "desktop-src" / "src" / "08-board.js"
PLUGIN_BUNDLE = REPO_ROOT / "desktop" / "plugin.js"
BASE_SLICES = PLUGIN_DIR / "_board" / "base_slices.py"


def test_base_slices_additive_board_v2_fields_from_live_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    root = "sw_board2_ui"
    try:
        bus.scope_open(conn, root_swarm_id=root, owner_session="owner_1", tier="B", vision_anchor="Board 2.0 UI", scope_id=root)
        bus.roster_upsert(conn, root, "owner_1", role_name="coordinator", role_profile="coordinator", parent_session="owner_1")
        bus.roster_upsert(conn, root, "worker_1", role_name="backend", role_profile="coder", parent_session="owner_1")
        bus.roster_upsert(conn, root, "worker_2", role_name="qa", role_profile="verifier", parent_session="owner_1")

        m_contract = bus.post_msg(
            conn, root, "owner_1", "coordinator", "contract", "API shape contract",
            channel="contracts", mentions=["worker_1"], cc=["worker_2"],
        )
        bus.post_msg(conn, root, "owner_1", "coordinator", "discovery_alert", "Premise changed", channel="announcements")
        bus.post_msg(conn, root, "owner_1", "coordinator", "handoff", "Baton pass", channel="contracts")
        bus.post_msg(conn, root, "worker_1", "backend", "info", "huddle one", channel="main", thread_kind="huddle", thread_id="huddle-1", huddle_max_turns=4)
        bus.react_to_message(conn, root, int(m_contract.board_seq or m_contract.msg_id or m_contract.id), "approved", "worker_2")

        payload = board_state.state_payload(conn, root, viewer="owner_1", scope_id=root)
        assert payload["ok"] is True

        active = payload["active_scope"]
        assert active["channels"] == ["main", "announcements", "contracts"]

        root_node = next(n for n in payload["scopes_tree"] if n["scope_id"] == root)
        assert root_node["channel_counts"]["contracts"] == 2
        assert root_node["channel_counts"]["announcements"] == 1
        assert root_node["discovery_alerts"] == 1
        assert root_node["huddles"] == 1
        assert root_node["reactions"] >= 1

        tc = payload["tree_counts"]
        assert tc["channels"] >= 3
        assert tc["discovery_alerts"] >= 1
        assert tc["huddles"] >= 1
        assert tc["reactions"] >= 1
        assert tc["handoffs"] >= 1
        assert tc["contracts"] >= 1

        # _build_messages_slice explicit SELECT carries the Board 2.0 message columns.
        by_seq = {int(m["seq"]): m for m in payload["messages"]}
        contract_msg = by_seq[int(m_contract.board_seq)]
        assert contract_msg["mentions"] == ["worker_1"]
        assert contract_msg["cc_mentions"] == ["worker_2"]
        assert contract_msg["reaction_counts"]["approved"] == 1
        assert contract_msg["delivery"]["state"] == "acted"
        assert contract_msg["delivery_state"] == "acted"
        assert isinstance(contract_msg["read_by"], dict) and isinstance(contract_msg["acted_by"], dict)
        huddle_msg = next(m for m in payload["messages"] if m["thread_kind"] == "huddle")
        assert huddle_msg["thread_id"] == "huddle-1"
        assert huddle_msg["huddle_status"]["turns"] == 1
        assert huddle_msg["huddle_max_turns"] == 4
    finally:
        bus.close_pooled(db)


def test_reaction_only_mutation_advances_board_watermark_and_slice_rev(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    root = "sw_board2_react"
    try:
        bus.scope_open(conn, root_swarm_id=root, owner_session="owner_1", tier="B", vision_anchor="Reactions", scope_id=root)
        bus.roster_upsert(conn, root, "owner_1", role_name="coordinator", role_profile="coordinator", parent_session="owner_1")
        bus.roster_upsert(conn, root, "worker_1", role_name="backend", role_profile="coder", parent_session="owner_1")
        msg = bus.post_msg(
            conn, root, "owner_1", "coordinator", "info", "Please review this",
            to_session="worker_1", channel="main",
        )
        board_state.clear_slice_cache()
        before = board_state.state_payload(conn, root, viewer="owner_1", scope_id=root)
        bmsg = next(m for m in before["messages"] if int(m["db_id"]) == int(msg))
        assert bmsg["delivery"]["state"] == "posted"

        bus.react_to_message(conn, root, int(msg.board_seq), "ack", "worker_1")
        after = board_state.state_payload(conn, root, viewer="owner_1", scope_id=root)
        assert after["watermark"] != before["watermark"]
        assert after["rev"] != before["rev"]
        assert after["slice_revs"]["board"] != before["slice_revs"]["board"]
        amsg = next(m for m in after["messages"] if int(m["db_id"]) == int(msg))
        assert amsg["reaction_counts"]["ack"] == 1
        assert amsg["delivery"]["state"] == "delivered"
    finally:
        board_state.clear_slice_cache()
        bus.close_pooled(db)


def test_base_slices_do_not_duplicate_schema_ddl():
    src = BASE_SLICES.read_text(encoding="utf-8")
    assert "CREATE TABLE" not in src
    assert "board_v2_slot" in src
    assert "channel_counts_by_scope" in src
    assert "board_channels" in src
    assert "message_reactions" in src
    assert "msg_cols" in src
    assert "sqlite_master" in src


def _find_desktop_node_modules() -> Path | None:
    if os.environ.get("HERMES_DESKTOP_NODE_MODULES"):
        cand = Path(os.environ["HERMES_DESKTOP_NODE_MODULES"])
        if (cand / "react" / "index.js").is_file():
            return cand
    local = os.environ.get("LOCALAPPDATA")
    home = Path(os.environ.get("HERMES_HOME") or (Path(local) / "hermes" if local else Path.home() / ".hermes"))
    for cand in (home / "hermes-agent" / "apps" / "desktop" / "node_modules",):
        if (cand / "react" / "index.js").is_file():
            return cand
    return None


def test_board_v2_ssr_contract_en_ar(tmp_path):
    node = shutil.which("node")
    app = _find_desktop_node_modules()
    if not node or app is None:
        pytest.skip("desktop node_modules / node unavailable for Desktop SSR contract")

    stub_path = tmp_path / "sdk-stub.mjs"
    stub_path.write_text(
        "\n".join(
            [
                "const s = globalThis.__HSW_SDK",
                "export const atom = s.atom",
                "export const useValue = s.useValue",
                "export const usePluginI18n = s.usePluginI18n",
                "export const useComposerSession = s.useComposerSession",
                "export const useQuery = s.useQuery",
                "export const cn = s.cn",
                "export const host = s.host",
                "export const PALETTE_AREA = s.PALETTE_AREA",
                "export const KEYBINDS_AREA = s.KEYBINDS_AREA",
                "export const StatusDot = p => s.StatusDot(p)",
                "export const PanelList = p => s.PanelList(p)",
                "export const PanelListRow = p => s.PanelListRow(p)",
                "export const PanelEmpty = p => s.PanelEmpty(p)",
                "export const SearchField = p => s.SearchField(p)",
                "export const MessageTextContent = p => s.MessageTextContent(p)",
                "export const GlyphSpinner = p => s.GlyphSpinner(p)",
                "export const DisclosureCaret = p => s.DisclosureCaret(p)",
                "export const CopyButton = p => s.CopyButton(p)",
                "export const QueryClient = s.QueryClient",
            ]
        ),
        encoding="utf-8",
    )
    source = PLUGIN_BUNDLE.read_text(encoding="utf-8")
    source = source.replace("from '@hermes/plugin-sdk'", f"from '{stub_path.as_uri()}'")
    source = source.replace("from 'react'", f"from '{(app / 'react' / 'index.js').as_uri()}'")
    source = source.replace("from 'react/jsx-runtime'", f"from '{(app / 'react' / 'jsx-runtime.js').as_uri()}'")
    under_test = tmp_path / "plugin-under-test.mjs"
    under_test.write_text(source, encoding="utf-8")

    runner = tmp_path / "run_board_v2_ssr.mjs"
    runner.write_text(
        """
import { pathToFileURL } from 'node:url'
const react = await import(process.env.HSW_REACT)
const jsxRuntime = await import(process.env.HSW_JSX)
const { renderToStaticMarkup } = await import(process.env.HSW_RDS)
const h = react.createElement
const state = {
  ok: true, v: 3,
  root_swarm: { id: 'sw-root', short: 'sw-root', owner: 'rt-viewer' },
  swarm: { id: 'sw-root', short: 'sw-root' },
  active_scope: { scope_id: 'scope-root', label: 'Primary', depth: 0, tier: 'B', state: 'open', channels: ['main', 'announcements', 'contracts'], breadcrumbs: [{ scope_id: 'scope-root', label: 'Primary', depth: 0 }] },
  scopes_tree: [{ scope_id: 'scope-root', label: 'Primary', depth: 0, member_count: 3, active_count: 1, channels: ['main', 'announcements', 'contracts'] }],
  overview: { goal: 'Ship Board 2.0', goal_title: 'Ship Board 2.0', goal_subtitle: '', needs_you: false, summary_progress: { done: 0, total: 3, active: 1 }, workstreams: [], team_preview: [], claims_summary: { active: [], deliverables: [], raw_evidence_count: 0 }, tasks: [], threads: [] },
  viewer: { session: 'rt-viewer', is_primary: true, unread: 0 },
  status: { run_status: 'running', closed: false },
  counts: { active: 1, members: 3, steps: 2, messages: 6, claims: 0, artifacts: 0 },
  tree_counts: { scopes: 1, active: 1, members: 3, steps: 2, messages: 6, claims: 0, artifacts: 0, channels: 3, discovery_alerts: 1, huddles: 1, reactions: 3 },
  members: [
    { session: 'rt-backend', scope_id: 'scope-root', scope_label: 'Primary', name: 'backend', role: 'backend', role_profile: 'coder', avatar_role: 'coder', state: 'active', display_state: 'working' },
    { session: 'rt-docs', scope_id: 'scope-root', scope_label: 'Primary', name: 'docs', role: 'docs', role_profile: 'documenter', avatar_role: 'documenter', state: 'active', display_state: 'working' },
    { session: 'rt-qa', scope_id: 'scope-root', scope_label: 'Primary', name: 'qa', role: 'qa', role_profile: 'verifier', avatar_role: 'verifier', state: 'waiting', display_state: 'waiting' }
  ],
  messages: [
    { seq: 10, board_seq: 10, db_id: 10, scope_id: 'scope-root', scope_label: 'Primary', sender_session: 'rt-backend', sender_label: 'backend', to_session: 'rt-qa', to_label: 'qa', kind: 'info', channel: 'contracts', ts: 1796600001, body: 'Mentions check', mentions: ['rt-docs'], cc_mentions: ['rt-qa'], reaction_counts: { ack: 2, eyes: 1 }, reactions: [{ reaction: 'ack', actor_name: 'docs' }, { reaction: 'eyes', actor_name: 'qa' }], delivery_state: 'delivered' },
    { seq: 11, board_seq: 11, db_id: 11, scope_id: 'scope-root', scope_label: 'Primary', sender_session: 'rt-backend', sender_label: 'backend', kind: 'discovery_alert', channel: 'announcements', ts: 1796600002, body: 'Shared premise broke', mentions: ['rt-qa'], reactions: [{ reaction: 'hold', actor_name: 'qa' }], delivery_state: 'acted' },
    { seq: 12, board_seq: 12, db_id: 12, scope_id: 'scope-root', scope_label: 'Primary', sender_session: 'rt-docs', sender_label: 'docs', to_session: 'rt-qa', to_label: 'qa', kind: 'handoff', channel: 'contracts', ts: 1796600003, body: 'Handoff baton', handoff: { to: 'qa', files: ['packages/desktop/src/08-board.js'], artifact_ids: [77] }, delivery_state: 'posted' },
    { seq: 13, board_seq: 13, db_id: 13, scope_id: 'scope-root', scope_label: 'Primary', sender_session: 'rt-docs', sender_label: 'docs', kind: 'contract', channel: 'contracts', ts: 1796600004, body: 'API contract', reactions: [{ reaction: 'approved', actor_name: 'qa' }], contract: { approved: ['qa'], vetoed: [], required: 1, satisfied: true }, delivery_state: 'delivered' },
    { seq: 14, board_seq: 14, db_id: 14, scope_id: 'scope-root', scope_label: 'Primary', sender_session: 'rt-backend', sender_label: 'backend', kind: 'ping', channel: 'main', thread_id: 'huddle-14', thread_kind: 'huddle', huddle_max_turns: 4, huddle_status: { turns: 2, max_turns: 4 }, ts: 1796600005, body: 'Huddle first' },
    { seq: 15, board_seq: 15, db_id: 15, scope_id: 'scope-root', scope_label: 'Primary', sender_session: 'rt-qa', sender_label: 'qa', kind: 'ping', channel: 'main', thread_id: 'huddle-14', thread_kind: 'huddle', huddle_max_turns: 4, huddle_status: { turns: 2, max_turns: 4 }, ts: 1796600006, body: 'Huddle second' }
  ],
  awaiting: { needs_you: false, steps: 0, escalations: 0, total: 0, human_escalations: [], internal_escalations: [], escalations_resolved: [], pending_approvals: [] },
  files: { all: [], items: [], counts: { all: 0, images: 0, notes: 0, diffs: 0, checks: 0 }, diffs: [], images: [], locks: [], notes: [] },
  artifacts: [], claims: [],
  metrics: { steps: { done: 0, total: 2 } },
  head_seq: 15, board_head_seq: 15
}
const stub = {
  atom: initial => { const a = { current: initial, get() { return this.current }, listen() { return () => {} }, set(v) { this.current = v } }; return a },
  useValue: a => a.get(),
  usePluginI18n: () => (key, ...args) => {
    const bundles = globalThis.__HSW_BUNDLES || {}
    const loc = globalThis.__HSW_LOCALE === 'ar' ? 'ar' : 'en'
    const walk = src => key.split('.').reduce((cur, part) => (cur && typeof cur === 'object' ? cur[part] : undefined), src)
    const val = walk(bundles[loc]) ?? walk(bundles.en) ?? walk(bundles.ar)
    if (typeof val === 'function') return String(val(...args))
    return typeof val === 'string' ? val : key
  },
  useComposerSession: () => ({ sessionId: 'rt-viewer', storedSessionId: 'stored-viewer' }),
  useQuery: () => ({ data: state, isError: false }),
  cn: (...parts) => parts.filter(Boolean).join(' '),
  host: { state: { focusedStoredSessionId: { get: () => 'stored-viewer' }, focusedSessionId: { get: () => 'rt-viewer' } }, composer: { insertText: () => true, focus: () => {} } },
  PALETTE_AREA: 'palette', KEYBINDS_AREA: 'keybinds',
  StatusDot: p => h('span', p), PanelList: ({ children }) => h('div', null, children),
  PanelListRow: ({ title }) => h('div', null, title), PanelEmpty: ({ title, description }) => h('div', null, title, description),
  SearchField: () => h('input', null), MessageTextContent: p => h('div', null, String((p && p.text) || '')),
  GlyphSpinner: () => h('span', null), DisclosureCaret: () => h('span', null), CopyButton: () => h('button', null, 'Copy'),
  QueryClient: class { constructor() { this._m = new Map() } getQueryData() {} setQueryData() {} invalidateQueries() {} }
}
globalThis.__HSW_SDK = stub
const mod = await import(process.env.HSW_UNDER_TEST + '?t=' + Date.now())
const plugin = mod.default
function renderLocale(locale) {
  globalThis.__HSW_LOCALE = locale
  const registered = []
  const ctx = {
    onDispose: () => {},
    onEvent: () => () => {},
    storage: { get: (key, fallback) => key === 'hsw:uiPlacement' ? 'composer' : key === 'ui.v3' ? { expanded: { 'stored-viewer': true }, scopeId: {}, tab: { 'stored-viewer': 'board' }, openSteps: {} } : fallback, set: () => {} },
    i18n: {
      locale,
      onLocaleChange: () => () => {},
      register: b => { globalThis.__HSW_BUNDLES = b },
      t: (k, ...args) => {
        const b = (globalThis.__HSW_BUNDLES && (globalThis.__HSW_BUNDLES[locale] || globalThis.__HSW_BUNDLES.en)) || {}
        const v = k.split('.').reduce((o, p) => (o && typeof o === 'object' ? o[p] : undefined), b)
        if (typeof v === 'function') return v(...args)
        return v !== undefined ? String(v) : k
      }
    },
    register: c => { registered.push(c); return () => {} },
    registerMany: cs => { registered.push(...cs); return () => {} },
    rest: async () => ({ ok: false }),
    socket: () => () => {}
  }
  plugin.register(ctx)
  const surface = registered.find(c => c.area === 'composer.top').render
  return renderToStaticMarkup(h(surface, { ctx }))
}
console.log(JSON.stringify({ en: renderLocale('en'), ar: renderLocale('ar') }))
""",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.update(
        {
            "HSW_REACT": (app / "react" / "index.js").as_uri(),
            "HSW_JSX": (app / "react" / "jsx-runtime.js").as_uri(),
            "HSW_RDS": (app / "react-dom" / "server.node.js").as_uri(),
            "HSW_UNDER_TEST": under_test.as_uri(),
        }
    )
    proc = subprocess.run([node, str(runner)], capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "React keys must be passed directly" not in proc.stderr, proc.stderr[-1000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    en = out["en"]
    ar = out["ar"]

    # Mentions / cc badges
    assert 'class="hsw-mention-badge"' in en and 'data-mention="docs"' in en and "@docs" in en
    assert 'class="hsw-cc-badge"' in en and 'data-cc="qa"' in en and "cc @qa" in en

    # Reactions ack/eyes/approved/veto/hold rendering
    for kind in ("ack", "eyes", "approved", "hold"):
        assert f'data-reaction="{kind}"' in en, kind
    assert ">Ack<" in en and ">Eyes<" in en and ">Approved<" in en and ">Hold<" in en
    assert "hsw-reaction-chip" in en

    # Delivery badges Posted / Delivered / Acted
    assert ">Posted<" in en and ">Delivered<" in en and ">Acted<" in en
    assert 'data-delivery-state="delivered"' in en and 'data-delivery-state="acted"' in en and 'data-delivery-state="posted"' in en

    # Scoped channel tabs
    assert 'role="tablist"' in en and 'class="hsw-channel-tabs"' in en
    assert 'data-channel="all"' in en and 'data-channel="contracts"' in en and 'data-channel="announcements"' in en and 'data-channel="main"' in en
    assert 'aria-selected="true"' in en and 'class="hsw-channel-tab is-on"' in en

    # Threads / huddles as expandable summary pills
    assert 'class="hsw-thread-pill is-huddle' in en
    assert 'data-thread-kind="huddle"' in en and 'data-thread-id="huddle-14"' in en
    assert 'aria-expanded="false"' in en and "aria-controls=\"hsw-thread-" in en
    assert "2/4 turns" in en and "@backend" in en and "@qa" in en
    assert "Huddle first" not in en and "Huddle second" not in en  # collapsed by default

    # discovery_alert highlight
    assert 'class="hsw-board-card is-discovery_alert' in en
    assert 'data-discovery-alert="1"' in en and "hsw-alert-banner" in en and "⚠️" in en and "Hold On!" in en

    # Handoff & contract cards
    assert 'data-kind-card="handoff"' in en and 'data-handoff-file="packages/desktop/src/08-board.js"' in en and 'data-handoff-artifact="77"' in en
    assert 'Baton → @qa' in en
    assert 'data-kind-card="contract"' in en and 'data-contract-status="approved"' in en and "1/1 approvals" in en

    # Concise vs technical log toggle + /swarm wrap control
    assert 'class="hsw-log-toggle"' in en and 'data-log-view="concise"' in en and 'data-log-view="technical"' in en
    assert 'aria-pressed="true"' in en and ">Concise<" in en and ">Technical<" in en
    assert 'data-board-wrap="1"' in en and 'data-board-command="/swarm wrap"' in en and ">Wrap up<" in en
    assert "data-board-tech" in PLUGIN_BUNDLE.read_text(encoding="utf-8")

    # Keyboard a11y + RTL AR labels
    assert 'role="tablist"' in en and 'role="tab"' in en and 'aria-label="Channels"' in en
    assert 'aria-label="Board log view"' in en and "aria-controls=" in en
    assert 'class="hsw-feed hsw-board-v2"' in ar and 'dir="rtl"' in ar
    assert "مختصر" in ar and "تقني" in ar and "القنوات" in ar and "مشاورة" in ar and "توقّف لحظة!" in ar and "الختام" in ar
    assert "hsw-channel-tab" in ar and 'data-thread-kind="huddle"' in ar
    assert "Baton" not in ar and "Hold On!" not in ar
