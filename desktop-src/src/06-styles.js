// ── semantic Dark & Light CSS variables (100% --ui-* / --hsw-*, zero #hex, zero --ui-bg-input) ──

const STYLE_ID = 'hermes-swarm-cockpit-styles-v1'

const CSS = `
.hsw-root,.hsw-fx-layer,.hsw-studio-card{
  color-scheme:dark;
  --hsw-surface:var(--ui-bg-elevated,rgba(24,24,27,.94));
  --hsw-surface-sub:var(--ui-bg-secondary,rgba(18,18,21,.78));
  --hsw-border:var(--ui-stroke-tertiary,rgba(255,255,255,.12));
  --hsw-fg:var(--ui-text-primary,rgb(244,244,245));
  --hsw-fg-muted:var(--ui-text-tertiary,rgb(161,161,170));
  --hsw-good-fg:rgb(110,231,183);
  --hsw-good-bg:rgba(16,185,129,.16);
  --hsw-warn-fg:rgb(252,211,77);
  --hsw-warn-bg:rgba(245,158,11,.18);
  --hsw-bad-fg:rgb(252,165,165);
  --hsw-bad-bg:rgba(239,68,68,.18);
  --hsw-info-fg:rgb(125,211,252);
  --hsw-info-bg:rgba(14,165,233,.16);
  --hsw-violet-fg:rgb(196,181,253);
  --hsw-violet-bg:rgba(139,92,246,.18);
  --hsw-muted-bg:rgba(255,255,255,.07);
  --hsw-accent:var(--ui-accent,rgb(59,130,246));
  box-sizing:border-box;
  display:flex;
  flex-direction:column;
  gap:8px;
  width:100%;
  min-width:0;
  color:var(--hsw-fg);
  font-size:.78rem;
  line-height:1.35;
  container:hsw-root / inline-size
}
[data-hermes-mode="light"] :is(.hsw-root,.hsw-fx-layer,.hsw-studio-card,.hsw-studio-dialog),
:root:not(.dark):not([data-hermes-mode="dark"]) :is(.hsw-root,.hsw-fx-layer,.hsw-studio-card,.hsw-studio-dialog){
  color-scheme:light;
  --hsw-surface:var(--ui-bg-elevated,rgb(255,255,255));
  --hsw-surface-sub:var(--ui-bg-secondary,rgb(244,244,245));
  --hsw-border:var(--ui-stroke-tertiary,rgba(24,24,27,.14));
  --hsw-fg:var(--ui-text-primary,rgb(24,24,27));
  --hsw-fg-muted:var(--ui-text-tertiary,rgb(82,82,91));
  --hsw-good-fg:rgb(6,95,70);
  --hsw-good-bg:rgba(16,185,129,.14);
  --hsw-warn-fg:rgb(146,64,14);
  --hsw-warn-bg:rgba(245,158,11,.18);
  --hsw-bad-fg:rgb(153,27,27);
  --hsw-bad-bg:rgba(239,68,68,.14);
  --hsw-info-fg:rgb(7,89,133);
  --hsw-info-bg:rgba(14,165,233,.14);
  --hsw-violet-fg:rgb(91,33,182);
  --hsw-violet-bg:rgba(139,92,246,.14);
  --hsw-muted-bg:rgba(24,24,27,.07)
}
@media (prefers-color-scheme: light){
  :root:not(.dark):not([data-hermes-mode="dark"]) :is(.hsw-root,.hsw-fx-layer,.hsw-studio-card,.hsw-studio-dialog){
    color-scheme:light;
    --hsw-surface:var(--ui-bg-elevated,rgb(255,255,255));
    --hsw-surface-sub:var(--ui-bg-secondary,rgb(244,244,245));
    --hsw-border:var(--ui-stroke-tertiary,rgba(24,24,27,.14));
    --hsw-fg:var(--ui-text-primary,rgb(24,24,27));
    --hsw-fg-muted:var(--ui-text-tertiary,rgb(82,82,91));
    --hsw-good-fg:rgb(6,95,70);
    --hsw-good-bg:rgba(16,185,129,.14);
    --hsw-warn-fg:rgb(146,64,14);
    --hsw-warn-bg:rgba(245,158,11,.18);
    --hsw-bad-fg:rgb(153,27,27);
    --hsw-bad-bg:rgba(239,68,68,.14);
    --hsw-info-fg:rgb(7,89,133);
    --hsw-info-bg:rgba(14,165,233,.14);
    --hsw-violet-fg:rgb(91,33,182);
    --hsw-violet-bg:rgba(139,92,246,.14);
    --hsw-muted-bg:rgba(24,24,27,.07)
  }
}
.hsw-root *,.hsw-studio-card *,.hsw-studio-dialog *{box-sizing:border-box}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.71rem;font-variant-numeric:tabular-nums}
.hsw-dot{display:inline-block;width:7px;height:7px;border-radius:999px;flex:none}
.hsw-dot-good{background:var(--hsw-good-fg)}
.hsw-dot-warn{background:var(--hsw-warn-fg)}
.hsw-dot-bad{background:var(--hsw-bad-fg)}
.hsw-dot-muted{background:var(--hsw-fg-muted)}
.hsw-composer-wrap{width:100%}
.hsw-band{display:flex;align-items:center;flex-wrap:wrap;gap:6px;width:100%;min-height:30px;padding:4px 8px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface);color:var(--hsw-fg);text-align:start;cursor:pointer}
.hsw-band:focus-visible,.hsw-btn:focus-visible,.hsw-mode-btn:focus-visible,.hsw-statusbar-pill:focus-visible,.hsw-avatar-inspectable:focus-visible{outline:2px solid var(--hsw-accent);outline-offset:1px}
.hsw-band-title{font-weight:600;margin-inline-end:2px}
.hsw-band-caret{margin-inline-start:auto;color:var(--hsw-fg-muted)}
.hsw-panel{padding:10px;border:1px solid var(--hsw-border);border-radius:10px;background:var(--hsw-surface);overflow-x:hidden}
.hsw-panel-highscale{gap:7px}
.hsw-empty{padding:12px;color:var(--hsw-fg-muted);text-align:center}
.hsw-header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.hsw-header-title{display:flex;align-items:center;gap:6px;min-width:0;flex:1 1 160px}
.hsw-title-text{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-header-actions{display:flex;align-items:center;flex-wrap:wrap;gap:4px;flex:0 1 auto}
.hsw-metrics-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.hsw-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 6px;border:1px solid var(--hsw-border);border-radius:6px;background:var(--hsw-surface-sub);max-width:100%}
.hsw-badge-scaling,.hsw-badge-workspace,.hsw-badge-cache{flex:0 1 auto}
.hsw-badge-strong{font-weight:600;color:var(--hsw-fg)}
.hsw-cache-saved{color:var(--hsw-fg-muted)}
.hsw-pill{display:inline-flex;align-items:center;gap:3px;padding:1px 6px;border-radius:999px;font-size:.67rem;font-weight:600;white-space:nowrap;max-width:100%}
.hsw-tone-good{color:var(--hsw-good-fg);background:var(--hsw-good-bg)}
.hsw-tone-warn{color:var(--hsw-warn-fg);background:var(--hsw-warn-bg)}
.hsw-tone-bad{color:var(--hsw-bad-fg);background:var(--hsw-bad-bg)}
.hsw-tone-info{color:var(--hsw-info-fg);background:var(--hsw-info-bg)}
.hsw-tone-violet{color:var(--hsw-violet-fg);background:var(--hsw-violet-bg)}
.hsw-tone-muted{color:var(--hsw-fg-muted);background:var(--hsw-muted-bg)}
.hsw-alert{display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:8px;border:1px solid var(--hsw-border)}
.hsw-alert-danger{background:var(--hsw-bad-bg);color:var(--hsw-bad-fg);border-color:var(--hsw-bad-fg)}
.hsw-alert-warn{background:var(--hsw-warn-bg);color:var(--hsw-warn-fg);border-color:var(--hsw-warn-fg)}
.hsw-alert-head{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
.hsw-alert-title{font-weight:700}
.hsw-alert-reason{color:var(--hsw-fg);font-size:.74rem}
.hsw-control-error{padding:5px 8px;border-radius:6px;border:1px solid var(--hsw-bad-fg);background:var(--hsw-bad-bg);color:var(--hsw-bad-fg);font-size:.72rem}
.hsw-alert-actions{display:flex;align-items:center;gap:6px;margin-top:2px}
.hsw-mode-toggle{display:inline-flex;align-items:center;gap:2px;padding:2px;border:1px solid var(--hsw-border);border-radius:7px;background:var(--hsw-surface-sub)}
.hsw-mode-toggle-compact{padding:1px}
.hsw-mode-btn{min-height:20px;padding:1px 6px;border:0;border-radius:5px;background:transparent;color:var(--hsw-fg-muted);font-size:.66rem;font-weight:600;cursor:pointer}
.hsw-mode-btn-active{background:var(--hsw-violet-bg);color:var(--hsw-violet-fg)}
.hsw-avatar{position:relative;display:inline-flex;align-items:center;justify-content:center;padding:0;border-radius:9px;border:1px solid var(--hsw-border);overflow:hidden;flex:none;isolation:isolate}
.hsw-avatar-inspectable{cursor:pointer;transition:transform .14s ease}
.hsw-avatar-inspectable:hover{transform:scale(1.04)}
.hsw-avatar-retired{opacity:.65}
.hsw-avatar-svg{position:relative;z-index:2;width:100%;height:100%;display:block;overflow:visible;image-rendering:crisp-edges;image-rendering:pixelated}
.hsw-av-aura{position:absolute;inset:-2px;z-index:1;pointer-events:none;border-radius:inherit;opacity:.22;background:radial-gradient(circle at 58% 62%,currentColor 0%,transparent 72%)}
.hsw-avatar[data-av-live="1"] .hsw-av-aura,.hsw-avatar[data-av-live="1"] [data-ms-layer="body-rig"],.hsw-avatar[data-av-live="1"] [data-ms-layer="head-rig"]{will-change:transform,opacity}
.hsw-avatar[data-av-state="blocked"]{border-color:var(--hsw-bad-fg)}
.hsw-av-bubble{display:inline-flex;align-items:center;gap:4px;max-width:170px;min-width:0;height:18px;padding:0 6px;border-radius:999px;border:1px solid var(--hsw-border);background:var(--hsw-muted-bg);color:var(--hsw-fg);font-size:.62rem;font-weight:600;overflow:hidden}
.hsw-av-bubble-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-av-bubble-ico{flex:none;font-weight:700}
.hsw-av-bubble-dots{display:inline-flex;align-items:center;gap:2px;flex:none}
.hsw-av-bubble-dots>span{width:3px;height:3px;border-radius:50%;background:currentColor;opacity:.45;animation:hsw-bubble-dot 1.2s ease-in-out infinite}
.hsw-av-bubble-dots>span:nth-child(2){animation-delay:.2s}
.hsw-av-bubble-dots>span:nth-child(3){animation-delay:.4s}
.hsw-st-writing,.hsw-st-running,.hsw-st-done,.hsw-st-celebrating{color:var(--hsw-good-fg);background:var(--hsw-good-bg);border-color:var(--hsw-good-fg)}
.hsw-st-thinking,.hsw-st-reading,.hsw-st-searching{color:var(--hsw-info-fg);background:var(--hsw-info-bg);border-color:var(--hsw-info-fg)}
.hsw-st-coordinating,.hsw-st-reviewing{color:var(--hsw-violet-fg);background:var(--hsw-violet-bg);border-color:var(--hsw-violet-fg)}
.hsw-st-waiting_tool{color:var(--hsw-warn-fg);background:var(--hsw-warn-bg);border-color:var(--hsw-warn-fg)}
.hsw-st-blocked{color:var(--hsw-bad-fg);background:var(--hsw-bad-bg);border-color:var(--hsw-bad-fg)}
.hsw-st-standby{color:var(--hsw-fg-muted);background:var(--hsw-muted-bg)}
.hsw-gamify-hud{display:flex;flex-direction:column;gap:7px;padding:8px 10px;border:1px solid var(--hsw-border);border-radius:9px;background:var(--hsw-surface-sub)}
.hsw-gamify-compact{padding:6px 8px;gap:5px}
.hsw-gamify-celebrate{border-color:var(--hsw-good-fg)}
.hsw-gamify-main{display:flex;align-items:center;gap:10px;min-width:0}
.hsw-gamify-meta{display:flex;flex-direction:column;gap:4px;flex:1 1 auto;min-width:0}
.hsw-gamify-top{display:flex;align-items:center;flex-wrap:wrap;gap:5px;min-width:0}
.hsw-rank-title{font-weight:700;color:var(--hsw-fg)}
.hsw-xp-wrap{display:flex;align-items:center;gap:8px;min-width:0}
.hsw-xp-track{flex:1 1 auto;min-width:60px;height:6px;border-radius:999px;background:var(--hsw-muted-bg);overflow:hidden}
.hsw-xp-fill{height:100%;border-radius:999px;background:var(--hsw-violet-fg);transition:width .28s ease}
.hsw-gamify-counters{display:flex;align-items:center;flex-wrap:wrap;gap:5px}
.hsw-absorb{position:relative;display:inline-flex;align-items:center;gap:4px}
.hsw-absorb-val{display:inline-block;transform-origin:center center}
.hsw-delta-popup{display:inline-flex;align-items:center;padding:0 5px;border-radius:999px;font-size:.63rem;font-weight:700;white-space:nowrap}
.hsw-fx-layer{position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;overflow:visible;z-index:2147483000;background:transparent}
.hsw-absorb-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:999px;border:1px solid transparent;font-size:10px;font-weight:700;line-height:1.2;white-space:nowrap;pointer-events:none}
.hsw-absorb-chip-overlay{position:fixed;left:0;top:0;z-index:2147483001;will-change:transform,opacity}
.hsw-fx-spark{position:fixed;width:5px;height:5px;border-radius:999px;pointer-events:none;z-index:2147483002;will-change:transform,opacity}
.hsw-mission-stepper{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-mission-shipped .hsw-mission-step{color:var(--hsw-good-fg)}
.hsw-mission-step{display:inline-flex;align-items:center;gap:4px;font-size:.64rem;font-weight:600;color:var(--hsw-fg-muted);white-space:nowrap}
.hsw-step-done{color:var(--hsw-good-fg)}
.hsw-step-current{color:var(--hsw-fg);font-weight:700}
.hsw-mission-dot{display:inline-flex;align-items:center;justify-content:center;width:13px;height:13px;border-radius:999px;border:1px solid var(--hsw-border);font-size:.55rem;flex:none}
.hsw-step-done .hsw-mission-dot{border-color:var(--hsw-good-fg);background:var(--hsw-good-bg);color:var(--hsw-good-fg)}
.hsw-step-current .hsw-mission-dot{border-color:var(--hsw-info-fg);background:var(--hsw-info-bg)}
.hsw-mission-lbl{white-space:nowrap}
.hsw-mission-conn{display:inline-block;width:10px;height:1px;background:var(--hsw-border)}
.hsw-ach-row{display:flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-ach-chip{display:inline-flex;align-items:center;gap:3px;padding:1px 6px;border-radius:999px;font-size:.64rem;font-weight:600;white-space:nowrap}
.hsw-ach-ico{flex:none}
.hsw-wave-banner{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;padding:6px 8px;border-radius:7px;border:1px solid var(--hsw-good-fg);background:var(--hsw-good-bg);color:var(--hsw-good-fg)}
.hsw-wave-title{font-weight:700}
.hsw-wave-sub{color:var(--hsw-fg);font-size:.7rem}
.hsw-workers-section{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-pyramid-group{display:flex;flex-direction:column;gap:5px;min-width:0}
.hsw-section-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.hsw-section-label{font-size:.68rem;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:var(--hsw-fg-muted)}
.hsw-leads-grid{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(min(220px,100%),1fr));gap:6px;min-width:0}
.hsw-worker-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-worker-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(230px,100%),1fr));gap:5px;max-height:420px;overflow-y:auto;padding-inline-end:2px}
.hsw-worker-row{display:flex;align-items:center;gap:8px;min-width:0;padding:6px 8px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface-sub);content-visibility:auto;contain-intrinsic-size:58px}
.hsw-worker-lead{border-color:var(--hsw-violet-fg)}
.hsw-worker-compact{padding:4px 6px;gap:6px}
.hsw-worker-body{display:flex;flex-direction:column;gap:3px;flex:1 1 auto;min-width:0}
.hsw-worker-main{display:flex;align-items:center;flex-wrap:wrap;gap:5px;min-width:0}
.hsw-worker-id{font-weight:600;color:var(--hsw-fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}
.hsw-worker-status{font-size:.7rem;color:var(--hsw-fg-muted);text-transform:capitalize}
.hsw-worker-saved{margin-inline-start:auto;color:var(--hsw-good-fg)}
.hsw-worker-meta{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-route-group{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-model-chip{color:var(--hsw-fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:150px}
.hsw-provider-chip{font-size:.68rem;color:var(--hsw-fg-muted)}
.hsw-btn{min-height:24px;padding:2px 8px;border:1px solid var(--hsw-border);border-radius:6px;background:var(--hsw-surface-sub);color:var(--hsw-fg);font-size:.72rem;cursor:pointer}
.hsw-btn:hover:not(:disabled){background:var(--hsw-muted-bg)}
.hsw-btn:disabled{opacity:.5;cursor:not-allowed}
.hsw-btn-active{border-color:var(--hsw-violet-fg);background:var(--hsw-violet-bg);color:var(--hsw-violet-fg)}
.hsw-btn-danger{color:var(--hsw-bad-fg);border-color:var(--hsw-bad-fg)}
.hsw-more-btn{align-self:flex-start}
.hsw-statusbar-pill{display:inline-flex;align-items:center;gap:5px;min-height:22px;padding:0 7px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--hsw-fg);cursor:pointer}
.hsw-statusbar-pill:hover{border-color:var(--hsw-border);background:var(--hsw-muted-bg)}
.hsw-settings{padding:12px;border:1px solid var(--hsw-border);border-radius:10px;background:var(--hsw-surface)}
.hsw-settings-title{margin:0;font-size:.96rem;font-weight:700}
.hsw-settings-sub{margin:0;color:var(--hsw-fg-muted)}
.hsw-settings-note{margin:0;padding:6px 8px;border-radius:6px;background:var(--hsw-info-bg);color:var(--hsw-info-fg);font-size:.74rem}
.hsw-settings-card{display:flex;flex-direction:column;gap:5px;padding:8px 10px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface-sub)}
.hsw-settings-card-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
.hsw-settings-card-title{font-size:.78rem;font-weight:700;color:var(--hsw-fg)}
.hsw-settings-prog{font-size:.69rem;color:var(--hsw-violet-fg)}
.hsw-settings-list{margin:4px 0 0;padding:0;display:flex;flex-direction:column;gap:6px}
.hsw-settings-item{padding:6px 8px;border:1px solid var(--hsw-border);border-radius:6px;background:var(--hsw-surface-sub)}
.hsw-settings-key{display:flex;align-items:center;gap:6px;font-weight:600}
.hsw-settings-desc{margin:2px 0 0;color:var(--hsw-fg-muted);font-size:.74rem}
.hsw-studio-backdrop{position:fixed;inset:0;z-index:10010;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,.62)}
.hsw-studio-dialog{width:min(92vw,640px)}
.hsw-studio-dialog-body{gap:12px}
.hsw-studio-card{display:flex;flex-direction:column;width:min(92vw,640px);max-height:85vh;border:1px solid var(--hsw-border);border-radius:12px;background:var(--hsw-surface);overflow:hidden}
.hsw-studio-head{display:flex;flex-direction:row;align-items:center;gap:8px;padding-bottom:8px;border-bottom:1px solid var(--hsw-border)}
.hsw-studio-card .hsw-studio-head{padding:10px 12px}
.hsw-studio-name{font-weight:700}
.hsw-studio-close{margin-inline-start:auto}
.hsw-studio-body{display:flex;flex-wrap:wrap;gap:12px}
.hsw-studio-card .hsw-studio-body{padding:12px;overflow-y:auto}
.hsw-studio-stage{display:flex;flex-direction:column;align-items:center;gap:8px;flex:1 1 200px}
.hsw-studio-frame{display:flex;align-items:center;justify-content:center;width:208px;height:208px;border:1px solid var(--hsw-border);border-radius:12px;background:var(--hsw-surface-sub);padding:6px}
.hsw-studio-avatar{width:192px;height:192px}
.hsw-studio-sidebar{display:flex;flex-direction:column;gap:8px;flex:1 1 220px;min-width:0}
.hsw-studio-pills{display:flex;flex-wrap:wrap;gap:4px}
.hsw-gantt-wrap{display:flex;flex-direction:column;gap:4px;padding:8px 0;border-top:1px solid var(--hsw-border)}
.hsw-gantt-scroll{max-height:180px;overflow-y:auto;width:100%}
.hsw-history-wrap{display:flex;flex-direction:column;gap:6px;padding:8px 0;border-top:1px solid var(--hsw-border)}
.hsw-artifact-wrap{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-artifact-head{display:flex;align-items:center;justify-content:space-between;gap:6px;min-width:0}
.hsw-artifact-path{color:var(--hsw-fg-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-artifact-pre{max-height:220px;overflow:auto;padding:8px;border:1px solid var(--hsw-border);border-radius:8px;background:var(--hsw-surface-sub);font-size:11px;white-space:pre-wrap;word-break:break-word;margin:0}
.hsw-error-boundary{display:flex;flex-direction:column;gap:6px;padding:10px 12px;border:1px solid var(--hsw-bad-fg);border-radius:8px;background:var(--hsw-bad-bg);color:var(--hsw-bad-fg);font-size:.76rem}
.hsw-error-boundary-fallback{display:flex;flex-direction:column;gap:6px}
[dir="rtl"].hsw-root{text-align:right}
[dir="rtl"] .hsw-band-title{text-align:right}
@keyframes hsw-bubble-dot{0%,100%{opacity:.3;transform:scale(.85)}50%{opacity:1;transform:scale(1.15)}}
@media (prefers-reduced-motion: reduce){
  .hsw-xp-fill,.hsw-avatar-inspectable{transition:none;transform:none}
  .hsw-av-bubble-dots>span,.hsw-absorb-chip-overlay,.hsw-fx-spark{animation:none!important}
}
@container hsw-root (max-width: 360px){
  .hsw-header{flex-direction:column;align-items:stretch}
  .hsw-metrics-bar{flex-direction:column;align-items:stretch}
  .hsw-badge{justify-content:space-between}
  .hsw-gamify-main{flex-direction:column;align-items:flex-start}
}
`

const ensureStyle = registerDispose => {
  if (typeof document === 'undefined' || !document.head) return
  let el = document.getElementById(STYLE_ID)
  if (!el) {
    el = document.createElement('style')
    el.id = STYLE_ID
    el.textContent = CSS
    document.head.appendChild(el)
  }
  if (typeof registerDispose === 'function') {
    registerDispose(() => {
      if (el && el.parentNode) el.parentNode.removeChild(el)
    })
  }
}
