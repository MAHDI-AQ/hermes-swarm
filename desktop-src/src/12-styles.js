// ── styles (Dark & Light semantic surfaces; zero --ui-bg-input / native <select>) ──

const CSS = `
/* ── Semantic theme tokens (Dark default + Light AA; zero extra #hex) ────── */
.hsw-root,.hsw-fx-layer,.hsw-lightbox,.hsw-past-overlay,.hsw-palette-backdrop{
  color-scheme:dark;
  --hsw-sink-1:rgba(11,11,12,.35);
  --hsw-sink-2:rgba(11,11,12,.52);
  --hsw-sink-3:rgba(11,11,12,.68);
  --hsw-frame-tint:rgba(255,255,255,.04);
  --hsw-chip-bg-mix:var(--ui-bg-base,#0b0b0c);
  --hsw-fg-on-accent:var(--ui-bg-base,#0b0b0c);
  --hsw-fg-on-warn:#0b0b0c;
  --hsw-good-fg:rgb(110,231,183);
  --hsw-warn-fg:rgb(252,211,77);
  --hsw-bad-fg:rgb(252,165,165);
  --hsw-info-fg:rgb(56,218,255);
  --hsw-violet-fg:rgb(196,155,255);
  --hsw-rose-fg:rgb(253,164,175);
  --hsw-blue-fg:rgb(147,197,253);
  --hsw-tone-bg-mix:14%;
  --hsw-tone-bd-mix:42%
}
:is([data-hermes-mode="light"],:root:not(.dark)) :is(.hsw-root,.hsw-fx-layer,.hsw-lightbox,.hsw-past-overlay,.hsw-palette-backdrop){
  color-scheme:light;
  --hsw-sink-1:color-mix(in srgb,var(--ui-bg-secondary) 82%,var(--ui-bg-base));
  --hsw-sink-2:color-mix(in srgb,var(--ui-bg-tertiary) 86%,var(--ui-bg-base));
  --hsw-sink-3:color-mix(in srgb,var(--ui-bg-elevated) 92%,var(--ui-bg-base));
  --hsw-frame-tint:color-mix(in srgb,var(--ui-text-primary) 5%,transparent);
  --hsw-chip-bg-mix:var(--ui-bg-base);
  --hsw-fg-on-accent:var(--ui-bg-base);
  --hsw-fg-on-warn:var(--ui-bg-base);
  --hsw-good-fg:color-mix(in srgb,var(--ui-green,rgb(21,128,61)) 72%,var(--ui-text-primary));
  --hsw-warn-fg:color-mix(in srgb,var(--ui-yellow,#d9a441) 42%,var(--ui-text-primary));
  --hsw-bad-fg:color-mix(in srgb,var(--ui-red,rgb(185,28,28)) 74%,var(--ui-text-primary));
  --hsw-info-fg:color-mix(in srgb,var(--ui-cyan,rgb(3,105,161)) 72%,var(--ui-text-primary));
  --hsw-violet-fg:color-mix(in srgb,rgb(109,40,217) 78%,var(--ui-text-primary));
  --hsw-rose-fg:color-mix(in srgb,rgb(190,18,60) 78%,var(--ui-text-primary));
  --hsw-blue-fg:color-mix(in srgb,var(--ui-accent,rgb(29,78,216)) 76%,var(--ui-text-primary));
  --hsw-tone-bg-mix:12%;
  --hsw-tone-bd-mix:36%
}
/* ── end theme tokens ── */

.hsw-root,.hsw-root *{box-sizing:border-box}
.hsw-root{display:flex;flex-direction:column;gap:6px;width:100%;min-width:0;max-width:100%;color:var(--ui-text-primary);container:hsw-root / inline-size}
.hsw-mono{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.71rem;color:var(--ui-text-tertiary)}
.hsw-muted{color:var(--ui-text-tertiary)}
.hsw-dim{color:var(--ui-text-tertiary)}
.hsw-sep{color:var(--ui-text-quaternary)}
.hsw-spacer{flex:1 1 auto;min-width:0}
.hsw-ellipsis{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}

.hsw-band{display:flex;align-items:center;gap:8px;width:100%;min-width:0;max-width:100%;height:26px;padding:0 8px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--ui-text-tertiary);font-size:.72rem;line-height:1;text-align:start;cursor:pointer;overflow-x:clip;overflow-y:visible;transition:background-color .1s ease,color .1s ease,border-color .1s ease}
.hsw-band:hover{background:var(--ui-row-hover-background);color:var(--ui-text-secondary)}
.hsw-band:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-band[data-state="open"]{background:var(--ui-bg-elevated);border-color:var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-band-title{font-weight:600;letter-spacing:.01em;color:var(--ui-text-secondary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-band[data-state="open"] .hsw-band-title{color:var(--ui-text-primary)}
.hsw-band-count{flex:0 1 auto;min-width:0}
.hsw-band-tele{display:inline-flex;align-items:center;gap:6px;min-width:0;overflow:visible;flex:0 1 auto}
.hsw-band-m{font-size:.64rem;color:var(--ui-text-tertiary);white-space:nowrap;flex:none}
.hsw-band-offline{color:var(--hsw-warn-fg)}
.hsw-band-caret{margin-inline-start:auto;color:var(--ui-text-quaternary);font-size:.8rem}
/* Compact status surface: pocket pill (three avatars + live diff summary). */
.hsw-status-pill{display:flex;align-items:center;gap:8px;width:100%;min-width:0;max-width:100%;height:26px;padding:0 8px;border:1px solid transparent;border-radius:8px;color:var(--ui-text-tertiary);font-size:.72rem;line-height:1;overflow-x:clip}
.hsw-status-pill:hover{border-color:var(--ui-stroke-tertiary)}
.hsw-status-avatars{display:inline-flex;align-items:center;flex:none;padding-inline-start:2px}
.hsw-status-avatar{display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;margin-inline-start:-4px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.54rem;line-height:1;text-transform:uppercase}
.hsw-status-avatar:first-child{margin-inline-start:0}
.hsw-status-avatar.is-more{color:var(--ui-text-quaternary)}
.hsw-status-diff{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.64rem;color:var(--ui-text-tertiary)}
.hsw-status-expand{margin-inline-start:auto;flex:none;min-height:24px;height:24px;padding:0 8px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.625rem;line-height:1;cursor:pointer;white-space:nowrap}
.hsw-status-expand:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-status-expand:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-band-transport,.hsw-band-state-mode,.hsw-transport-pill{display:inline-flex;align-items:center;justify-content:center;flex:none;min-width:0;height:14px;padding:0 4px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.52rem;line-height:1;letter-spacing:.04em;text-transform:uppercase;color:var(--ui-text-tertiary)}
.hsw-band-transport.is-live,.hsw-band-state-mode.is-live,.hsw-transport-pill.is-live{color:var(--ui-green,rgb(31,138,101));border-color:transparent;background:transparent}
.hsw-band-transport.is-poll,.hsw-band-state-mode.is-poll,.hsw-transport-pill.is-poll{color:var(--ui-muted-foreground,inherit)}
.hsw-band-skew{flex:none;padding:0 5px;border-radius:999px;border:1px solid var(--ui-yellow,#d9a441);font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.54rem;line-height:1.4;color:var(--hsw-warn-fg);white-space:nowrap}
.hsw-band-state{display:flex;align-items:center;gap:8px;width:100%;min-width:0;height:26px;padding:0 10px;border:1px dashed var(--ui-stroke-tertiary);border-radius:8px;color:var(--ui-text-tertiary);font-size:.72rem;line-height:1}
.hsw-band-state.is-error{border-color:var(--ui-yellow,#d9a441)}
.hsw-band-state-title{font-weight:600;color:var(--ui-text-secondary);white-space:nowrap;flex:none}
.hsw-band-state.is-error .hsw-band-state-title{color:var(--hsw-warn-fg)}
.hsw-band-state-msg{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.66rem;color:var(--ui-text-tertiary)}
.hsw-band-state-hint{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.66rem;color:var(--ui-text-quaternary)}
.hsw-band-state .hsw-spacer,.hsw-band-state>.hsw-spacer{flex:1 1 auto}
.hsw-band-retry{flex:none;min-height:24px;height:24px;padding:0 9px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.64rem;line-height:1;cursor:pointer}
.hsw-band-retry:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-band-retry.is-quiet{border-color:transparent;background:transparent;color:var(--ui-text-tertiary)}
.hsw-band-retry:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-version-banner{display:flex;align-items:center;flex-wrap:wrap;gap:2px 8px;margin:0 14px 4px;padding:4px 8px;border-radius:6px;border:1px solid var(--ui-yellow,#d9a441);background:var(--ui-bg-tertiary);font-size:.66rem;line-height:1.3;color:var(--ui-text-secondary)}
.hsw-version-banner.is-partial{border-color:var(--ui-stroke-tertiary)}
.hsw-version-k{font-weight:700;font-size:.58rem;letter-spacing:.06em;text-transform:uppercase;color:var(--hsw-warn-fg);flex:none}
.hsw-version-body{min-width:0}
.hsw-version-fix{min-width:0;font-size:.62rem;color:var(--ui-text-quaternary)}
.hsw-window-more{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:8px;padding:6px 0 2px}
.hsw-window-more-btn{min-height:24px;padding:0 10px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.68rem;line-height:1;cursor:pointer}
.hsw-window-more-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-window-more-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-members-empty{display:flex;justify-content:center;padding:12px 0}
.hsw-head-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;min-height:24px;padding:0 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.6rem;font-weight:650;letter-spacing:.02em;cursor:pointer;transition:background-color .12s ease,color .12s ease,border-color .12s ease}
.hsw-head-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-head-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-fx-layer{position:fixed;inset:0;width:100vw;height:100vh;margin:0;padding:0;border:0;background:transparent;pointer-events:none;overflow:visible;z-index:2147483000}
.hsw-fx-layer:popover-open{position:fixed;inset:0;width:100vw;height:100vh;margin:0;padding:0;border:0;background:transparent;overflow:visible}
.hsw-pill{display:inline-flex;align-items:center;justify-content:center;min-width:1.1rem;height:1.1rem;padding:0 .35rem;border-radius:999px;background:var(--ui-accent);color:var(--hsw-fg-on-accent);font-size:.625rem;font-weight:700;line-height:1}
.hsw-pill-wait{background:var(--ui-yellow,#d9a441);color:var(--hsw-fg-on-warn);font-weight:700}

.hsw-panel{position:relative;display:flex;flex-direction:column;min-height:300px;max-height:78vh;min-width:0;max-width:100%;border:1px solid var(--ui-stroke-secondary);border-radius:12px;background:color-mix(in srgb,var(--ui-bg-chrome) 88%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);box-shadow:0 16px 40px rgba(0,0,0,.38);overflow:visible;container:hsw-panel / inline-size}
.hsw-resize{position:absolute;inset:0 0 auto 0;height:7px;cursor:ns-resize;background:transparent;z-index:3}
.hsw-resize:hover{background:linear-gradient(to bottom,var(--ui-accent) 0 1px,transparent 1px)}

.hsw-head-wrap{display:flex;flex-direction:column;border-radius:11px 11px 0 0;background:color-mix(in srgb,var(--ui-bg-elevated) 70%,var(--hsw-chip-bg-mix));border-bottom:1px solid var(--ui-stroke-tertiary);overflow:visible;min-width:0}
.hsw-head{display:flex;align-items:center;gap:8px;min-height:36px;min-width:0;padding-block:6px 2px;padding-inline:14px 10px}
.hsw-head-title{font-size:.84rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-head-scope{flex:0 1 auto;max-width:160px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 7px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);font-size:.64rem;color:var(--ui-text-secondary)}
.hsw-live-badge{display:inline-flex;align-items:center;gap:5px;flex:none;font-size:.7rem;font-weight:550;color:var(--ui-text-tertiary);margin-inline-end:4px}
.hsw-live-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary)}
.hsw-live-badge.is-live{color:var(--ui-text-secondary)}
.hsw-live-badge.is-live .hsw-live-dot{background:var(--ui-green,rgb(31,138,101));box-shadow:0 0 6px color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,transparent)}
.hsw-live-badge.is-idle .hsw-live-dot{background:var(--ui-text-tertiary);opacity:.75}
.hsw-live-badge.is-paused{color:var(--hsw-warn-fg)}
.hsw-live-badge.is-paused .hsw-live-dot,.hsw-live-dot.is-paused{background:var(--hsw-warn-fg)}
.hsw-live-badge.is-cancelled{color:var(--hsw-warn-fg)}
.hsw-live-badge.is-cancelled .hsw-live-dot{background:var(--ui-yellow,#d9a441)}
.hsw-band-count.is-cancelled{color:var(--hsw-warn-fg)}
.hsw-icon-btn{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.75rem;cursor:pointer}
.hsw-icon-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-icon-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-cap-profile{display:inline-flex;align-items:center;gap:5px;flex:none;max-width:180px;min-width:0;padding:1px 7px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);font-size:.62rem;color:var(--ui-text-tertiary)}
.hsw-cap-profile-k{font-size:.56rem;font-weight:650;letter-spacing:.07em;text-transform:uppercase;color:var(--ui-text-tertiary);flex:none}
.hsw-cap-profile-v{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-secondary);font-size:.64rem}
.hsw-cap-strip{display:flex;align-items:center;flex-wrap:wrap;gap:2px 10px;min-width:0;padding:0 14px 5px;font-size:.64rem;line-height:1.25;color:var(--ui-text-tertiary)}
.hsw-cap-item{display:inline-flex;align-items:baseline;gap:4px;min-width:0;white-space:nowrap}
.hsw-cap-item+.hsw-cap-item::before{content:'·';color:var(--ui-text-quaternary);margin-inline-end:2px;align-self:center}
.hsw-cap-k{font-size:.56rem;font-weight:650;letter-spacing:.07em;text-transform:uppercase;color:var(--ui-text-tertiary)}
.hsw-cap-v{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.64rem;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hsw-cap-v.is-missing{color:var(--ui-text-tertiary)}
.hsw-cap-item.is-degraded .hsw-cap-v{color:var(--hsw-warn-fg)}
.hsw-cap-state{align-items:center}
.hsw-cap-state .hsw-cap-dot{width:5px;height:5px;border-radius:50%;background:var(--ui-green,rgb(31,138,101));opacity:.8;flex:none}

.hsw-tabs{display:flex;align-items:center;gap:14px;padding:0 14px;overflow:visible;min-width:0}
.hsw-tab{position:relative;display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 2px;border:0;border-bottom:2px solid transparent;background:transparent;color:var(--ui-text-tertiary);font-size:.76rem;font-weight:550;cursor:pointer;overflow:visible;transition:color .12s ease,border-color .12s ease}
.hsw-tab:hover{color:var(--ui-text-secondary)}
.hsw-tab.is-on{color:var(--ui-text-primary);border-bottom-color:var(--ui-text-primary)}
.hsw-tab:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-2px;border-radius:4px}
.hsw-tab-n{font-size:.7rem;font-weight:500;color:var(--ui-text-quaternary)}
.hsw-tab.is-on .hsw-tab-n{color:var(--ui-text-secondary)}
.hsw-tab-alert{display:inline-flex;align-items:center;justify-content:center;width:14px;height:14px;border-radius:999px;background:var(--ui-yellow,#d9a441);color:var(--hsw-fg-on-warn);font-size:.62rem;font-weight:700}

.hsw-breadcrumbs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-height:26px;min-width:0;max-width:100%;padding:3px 14px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);font-size:.68rem}
.hsw-crumb-group{display:inline-flex;align-items:center;gap:4px;min-width:0;max-width:100%}
.hsw-crumb-sep{color:var(--ui-text-quaternary);flex:none}
.hsw-crumb{display:inline-flex;align-items:center;gap:4px;min-width:0;max-width:100%;padding:2px 7px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;cursor:pointer}
.hsw-crumb:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-crumb.is-active{background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-weight:600}
.hsw-crumb-lbl{flex:0 1 auto;min-width:0;max-width:min(190px,60cqi);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-crumb-iter,.hsw-crumb-count{font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-quaternary);flex:none;white-space:nowrap}
.hsw-scope-chip{border:0;cursor:pointer;text-transform:none}
.hsw-scope-chip:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-body{display:flex;min-width:0;min-height:0;flex:1;overflow:hidden}
.hsw-rows{display:flex;min-width:0;min-height:0;flex:1;flex-direction:column;gap:8px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none;padding:22px 14px 12px}
.hsw-overview{gap:10px}
.hsw-section{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-ws-grid,.hsw-team-grid{display:flex;flex-direction:column;gap:6px;overflow:visible;min-width:0}
.hsw-section-label{font-size:.72rem;font-weight:600;color:var(--ui-text-primary);padding:2px 2px 0}
.hsw-section-label-inline{font-size:.62rem;font-weight:650;letter-spacing:.07em;text-transform:uppercase;color:var(--ui-text-tertiary)}

.hsw-card{min-width:0;max-width:100%;border:1px solid var(--ui-stroke-tertiary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-secondary) 72%,var(--hsw-sink-2));padding:10px 12px;text-align:start;color:var(--ui-text-primary)}
.hsw-needs-you{display:flex;align-items:center;gap:10px;padding:9px 12px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent);border-radius:10px;background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);font-size:.74rem;color:var(--ui-text-primary)}
.hsw-needs-you-body{display:flex;flex-direction:column;gap:4px;flex:1;min-width:0}
.hsw-needs-you-list{display:flex;flex-wrap:wrap;gap:6px}
.hsw-esc-chip{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--hsw-sink-2);color:var(--ui-text-secondary);font-size:.68rem;cursor:pointer}
.hsw-esc-chip:hover{border-color:var(--ui-stroke-primary);color:var(--ui-text-primary)}
.hsw-link-btn{flex:none;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.68rem;font-weight:550;padding:3px 9px;cursor:pointer}
.hsw-link-btn:hover{background:var(--ui-row-hover-background)}

.hsw-goal-card{display:flex;flex-direction:column;gap:5px}
.hsw-goal-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.hsw-vision-chip{padding:1px 7px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.62rem;color:var(--ui-text-tertiary);max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-goal-title{font-size:.82rem;font-weight:650;line-height:1.35;color:var(--ui-text-primary)}
.hsw-goal-sub{font-size:.74rem;line-height:1.45;color:var(--ui-text-tertiary)}
.hsw-inline-toggle{border:0;background:transparent;color:var(--ui-accent);font-size:.7rem;cursor:pointer;padding:0;padding-inline-start:6px}

.hsw-tasks-bar{padding:0;overflow:visible;overflow-anchor:none}
.hsw-tasks-bar>.hsw-accordion-btn{border-radius:10px}
.hsw-accordion-btn{display:flex;align-items:center;gap:8px;width:100%;padding:9px 12px;border:0;background:transparent;color:var(--ui-text-primary);font-size:.76rem;text-align:start;cursor:pointer}
.hsw-accordion-btn:hover{background:var(--ui-row-hover-background)}
.hsw-check-ring{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:700;flex:none}
.hsw-check-ring.is-done{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 20%,transparent);color:var(--ui-green,rgb(31,138,101))}
.hsw-check-ring.is-cancelled{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,transparent);color:var(--hsw-warn-fg)}
.hsw-tasks-summary{font-weight:550}
.hsw-accordion-body{display:flex;flex-direction:column;gap:4px;padding:6px 12px 10px;border-top:1px solid var(--ui-stroke-tertiary);overflow-anchor:none}
.hsw-task-row{display:flex;align-items:center;gap:8px;min-height:24px;padding:2px 4px;border-radius:6px;font-size:.73rem;color:var(--ui-text-secondary)}
.hsw-task-row:hover{background:var(--ui-row-hover-background)}
.hsw-task-name{color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-task-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-locks-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:4px;padding-top:6px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-lock-pill{display:inline-flex;align-items:center;gap:4px;max-width:100%;min-width:0;overflow:hidden;padding:1px 6px;border-radius:5px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);font-size:.64rem;color:var(--ui-text-secondary)}
.hsw-lock-pill>*{flex:none}
.hsw-lock-pill>.hsw-mono{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.hsw-ws-card{display:flex;flex-direction:column;gap:5px;width:100%;min-width:0;max-width:100%;text-align:start;cursor:pointer;container:hsw-card / inline-size;overflow-x:clip;overflow-y:visible;transition:background-color .12s ease,border-color .12s ease}
.hsw-ws-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-ws-card.is-live{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 36%,var(--ui-stroke-tertiary))}
.hsw-ws-top{display:flex;flex-direction:column;align-items:stretch;gap:5px;width:100%;min-width:0;overflow:visible}
.hsw-ws-title{flex:1 1 auto;min-width:120px;font-size:.78rem;font-weight:600;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-ws-state{font-size:.7rem;color:var(--ui-text-tertiary);flex:none}
.hsw-ws-state.is-good{color:var(--ui-text-tertiary)}
.hsw-ws-state.is-active{color:var(--hsw-good-fg)}
.hsw-ws-state.is-review{color:var(--hsw-info-fg)}
.hsw-ws-state.is-warn{color:var(--hsw-warn-fg)}
.hsw-ws-state.is-cancelled{color:var(--hsw-warn-fg);padding:1px 6px;border-radius:999px;background:color-mix(in srgb,var(--hsw-warn-fg) 12%,transparent);border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 34%,transparent)}
.hsw-ws-state.is-bad{color:var(--hsw-bad-fg)}
.hsw-stopped-pill{font-size:.64rem;color:var(--hsw-warn-fg);flex:none}
.hsw-ws-tele{font-size:.66rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums;flex:0 1 auto;min-width:0;max-width:100%;display:inline-flex;flex-wrap:wrap;align-items:center;gap:2px}
.hsw-ws-members{display:flex;flex-wrap:wrap;align-items:center;gap:4px;padding-inline-start:15px}
.hsw-ws-chip{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);font-size:.64rem;line-height:1.35;color:var(--ui-text-secondary);cursor:pointer;transition:border-color .12s ease,background-color .12s ease}
.hsw-ws-chip:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-ws-chip.is-working{color:var(--hsw-good-fg);border-color:color-mix(in srgb,var(--hsw-good-fg) 38%,transparent);background:color-mix(in srgb,var(--hsw-good-fg) 9%,transparent)}
.hsw-ws-chip.is-review{color:var(--hsw-info-fg);border-color:color-mix(in srgb,var(--hsw-info-fg) 38%,transparent)}
.hsw-ws-chip.is-warn{color:var(--hsw-warn-fg);border-color:color-mix(in srgb,var(--hsw-warn-fg) 40%,transparent)}
.hsw-ws-chip.is-bad{color:var(--hsw-bad-fg);border-color:color-mix(in srgb,var(--hsw-bad-fg) 40%,transparent)}
.hsw-ws-chip.is-parked{color:var(--ui-text-secondary)}
.hsw-ws-chip.is-retired{color:var(--ui-text-quaternary);opacity:.65}
.hsw-ws-chip-dot{width:5px;height:5px;border-radius:50%;background:var(--ui-text-quaternary);flex:none}
.hsw-ws-chip-dot.is-working{background:var(--ui-green,rgb(31,138,101));animation:hsw-pulse 2s ease-in-out infinite}
.hsw-ws-chip-dot.is-review{background:var(--ui-cyan,rgb(76,127,140))}
.hsw-ws-chip-dot.is-warn{background:var(--ui-yellow,#d9a441)}
.hsw-ws-chip-dot.is-bad{background:var(--ui-red,rgb(207,45,86))}
.hsw-ws-chip-dot.is-parked{border:1px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 60%,var(--ui-text-quaternary));background:transparent;box-sizing:border-box}
.hsw-ws-chip-more{font-size:.62rem;color:var(--ui-text-quaternary);padding:0 3px}
.hsw-ws-whisper{display:flex;align-items:center;gap:5px;padding-inline-start:15px;font-size:.69rem;color:var(--ui-text-secondary);min-width:0}
.hsw-ws-desc{font-size:.72rem;line-height:1.4;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-inline-start:15px}
.hsw-prog-wrap{display:inline-flex;align-items:center;gap:8px;flex:none;max-width:100%;min-width:0}
.hsw-prog-track{width:46px;height:4px;border-radius:999px;background:var(--ui-bg-quaternary);overflow:hidden}
.hsw-prog-fill{width:100%;height:100%;border-radius:999px;background:var(--ui-text-tertiary);transform-origin:left center;transition:transform .25s ease}
.hsw-prog-fill.is-good,.hsw-prog-fill.is-active{background:var(--ui-green,rgb(31,138,101))}
.hsw-prog-fill.is-review{background:var(--ui-cyan,rgb(76,127,140))}
.hsw-prog-fill.is-warn{background:var(--ui-yellow,#d9a441)}
.hsw-prog-fill.is-cancelled{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 72%,var(--ui-text-tertiary))}
.hsw-prog-fill.is-bad{background:var(--ui-red,rgb(207,45,86))}

.hsw-dot-parked{display:inline-block;width:7px;height:7px;border-radius:50%;border:1.5px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 55%,var(--ui-text-quaternary));background:transparent;box-sizing:border-box;flex:none}
.hsw-dot-review{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ui-cyan,rgb(76,127,140));flex:none}
.hsw-dot-pulse{animation:hsw-pulse 2s ease-in-out infinite}
@keyframes hsw-pulse{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 45%,transparent)}50%{box-shadow:0 0 0 3px transparent}}

.hsw-handoff-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:6px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--hsw-sink-1)}
.hsw-handoff-chip{display:inline-flex;align-items:center;gap:4px;max-width:100%;padding:2px 8px;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 35%,transparent);border-radius:999px;background:color-mix(in srgb,var(--hsw-warn-fg) 10%,transparent);color:var(--hsw-warn-fg);font-size:.66rem;cursor:pointer;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1),background-color .12s ease}
.hsw-handoff-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}
.hsw-handoff-chip:hover{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,transparent)}

.hsw-drill-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px 8px}
.hsw-back-btn{display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.7rem;font-weight:550;cursor:pointer}
.hsw-back-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-drill-summary{display:flex;flex-direction:column;gap:6px}
.hsw-evidence-collapse{border:1px solid var(--ui-stroke-tertiary);border-radius:8px;overflow:visible}
.hsw-issue-pill{padding:0 5px;border-radius:999px;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) var(--hsw-tone-bd-mix),transparent);background:color-mix(in srgb,var(--hsw-warn-fg) var(--hsw-tone-bg-mix),transparent);color:var(--hsw-warn-fg);font-size:.61rem;font-weight:600;white-space:nowrap;flex:none}
.hsw-ws-jump{display:inline-flex;align-items:center;padding:1px 6px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--hsw-sink-2);color:var(--ui-text-tertiary);font-size:.61rem;cursor:pointer}
.hsw-ws-jump:hover{border-color:var(--ui-accent);color:var(--ui-accent)}
.hsw-ws-jump-btn{font-size:.67rem;white-space:nowrap}
.hsw-ws-filter-bar{display:flex;align-items:center;flex-wrap:wrap;gap:4px;padding:4px 14px 6px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);min-width:0}
.hsw-ws-filter-pill{display:inline-flex;align-items:center;gap:4px;max-width:100%;min-width:0;padding:2px 7px;font-size:.66rem}
.hsw-ws-filter-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}

.hsw-team-card{position:relative;display:flex;align-items:center;gap:10px;width:100%;min-width:0;max-width:100%;cursor:pointer;container:hsw-card / inline-size;overflow-x:clip;overflow-y:visible;transition:background-color .12s ease,border-color .12s ease}
.hsw-team-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-team-card.is-live,.hsw-member-card.is-live{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 28%,var(--ui-stroke-tertiary))}
.hsw-standby-veil{position:absolute;inset:0;border-radius:inherit;pointer-events:none;z-index:2;background:color-mix(in srgb,var(--ui-text-tertiary) 14%,transparent);box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ui-text-tertiary) 16%,transparent);transition:opacity .22s ease}
.hsw-team-card.is-standby .hsw-avatar,.hsw-member-card.is-standby .hsw-avatar{position:relative;z-index:3}
.hsw-team-card.is-standby .hsw-team-info,.hsw-member-card.is-standby .hsw-member-body{opacity:.82;transition:opacity .22s ease}
.hsw-team-info{display:flex;flex-direction:column;gap:3px;min-width:0;flex:1;overflow:visible}
.hsw-team-top{display:flex;align-items:center;flex-wrap:wrap;row-gap:3px;gap:6px;min-width:0;overflow:visible}
.hsw-team-name{font-size:.78rem;font-weight:600;color:var(--ui-text-primary);min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-team-preview{font-size:.72rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-parked-chip{display:inline-flex;align-items:center;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);font-size:.6rem;color:var(--ui-text-tertiary);flex:none}
.hsw-activity-pill{display:inline-flex;align-items:center;gap:5px;min-width:0;max-width:100%;overflow:hidden;padding:2px 7px;border-radius:6px;border:1px solid color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 28%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 8%,var(--hsw-sink-2));color:var(--ui-text-primary);font-size:.67rem;line-height:1.25;align-self:flex-start}
.hsw-activity-pill.is-escalate,.hsw-activity-pill.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 8%,var(--hsw-sink-2))}
.hsw-act-ico{flex:none;opacity:.9;color:var(--ui-green,rgb(31,138,101))}
.hsw-activity-pill.is-escalate .hsw-act-ico,.hsw-activity-pill.is-wait .hsw-act-ico{color:var(--hsw-warn-fg)}
.hsw-activity-label{flex:1 100 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
/* Inside a width-constrained pill (drawer head, member card) the label truncates long before the timer
   (shrink 100 vs 1); the timer still yields as a last resort so the pill never clips its own box. */
.hsw-activity-pill>.hsw-elapsed{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-eq-bars{display:inline-flex;align-items:flex-end;gap:1.5px;height:10px;flex:none}
.hsw-eq-bar{width:2px;height:10px;border-radius:1px;background:var(--ui-green,rgb(31,138,101));transform-origin:bottom center;animation:hsw-eq .9s ease-in-out infinite}
.hsw-eq-bar:nth-child(2){animation-delay:.2s}
.hsw-eq-bar:nth-child(3){animation-delay:.4s}
@keyframes hsw-eq{0%,100%{transform:scaleY(.32)}50%{transform:scaleY(1)}}

.hsw-avatar{position:relative;display:inline-flex;align-items:center;justify-content:center;padding:0;border-radius:9px;border:1px solid var(--ui-stroke-tertiary);overflow:hidden;flex:none;isolation:isolate}
.hsw-avatar.is-inspectable{cursor:pointer;transition:transform .14s ease,box-shadow .14s ease,border-color .14s ease}
.hsw-avatar.is-inspectable:hover{transform:scale(1.04);box-shadow:0 0 0 1.5px var(--ui-accent),0 4px 12px rgba(0,0,0,.35)}
.hsw-avatar.is-inspectable:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-avatar-svg{position:relative;z-index:2;width:100%;height:100%;display:block;overflow:visible;image-rendering:crisp-edges;image-rendering:pixelated}
.hsw-avatar-svg [data-ms-layer="eyes-open"],.hsw-avatar-svg [data-ms-layer="eyes-happy"],.hsw-avatar-svg [data-ms-layer="eyes-squint"],.hsw-avatar-svg [data-ms-layer="eyes-wide"],.hsw-avatar-svg [data-ms-layer="pose-action"],.hsw-avatar-svg [data-ms-layer="fx-layer"]{transition:opacity .22s ease}
.hsw-av-aura{position:absolute;inset:-2px;z-index:1;pointer-events:none;border-radius:inherit;opacity:0;background:radial-gradient(circle at 58% 62%,color-mix(in srgb,currentColor 38%,transparent) 0%,transparent 72%)}
.hsw-avatar[data-av-live="1"] .hsw-av-aura,.hsw-avatar[data-av-live="1"] [data-ms-layer="body-rig"],.hsw-avatar[data-av-live="1"] [data-ms-layer="head-rig"],.hsw-avatar[data-av-live="1"] [data-ms-layer="screen-glow"]{will-change:transform,opacity}
.hsw-avatar [data-ms-layer="body-rig"]{transform-box:view-box;transform-origin:64px 98px}
.hsw-avatar [data-ms-layer="head-rig"]{transform-box:view-box;transform-origin:64px 72px}
.hsw-avatar [data-ms-layer="hair-back"]{transform-box:view-box;transform-origin:64px 36px}
.hsw-avatar [data-ms-layer="pose-action"],.hsw-avatar [data-ms-layer="fx-layer"],.hsw-avatar [data-ms-layer="key-sparks"]{transform-box:fill-box;transform-origin:center center}
.hsw-avatar [data-ms-layer="pose-b"],.hsw-avatar [data-ms-layer="eyes-blink"]{opacity:0}
.hsw-avatar[data-av-state="writing"] .hsw-av-aura,.hsw-avatar[data-av-state="running"] .hsw-av-aura,.hsw-avatar[data-av-state="coordinating"] .hsw-av-aura{opacity:.52}
.hsw-avatar[data-av-state="thinking"] .hsw-av-aura,.hsw-avatar[data-av-state="reading"] .hsw-av-aura,.hsw-avatar[data-av-state="searching"] .hsw-av-aura,.hsw-avatar[data-av-state="reviewing"] .hsw-av-aura{opacity:.42}
.hsw-avatar[data-av-state="standby"] .hsw-av-aura,.hsw-avatar[data-av-state="waiting_tool"] .hsw-av-aura{opacity:.18}
.hsw-avatar[data-av-state="blocked"]{border-color:color-mix(in srgb,var(--hsw-bad-fg) 58%,transparent)}
.hsw-avatar[data-av-state="blocked"] .hsw-av-aura{opacity:.68;background:radial-gradient(circle at 50% 50%,color-mix(in srgb,var(--hsw-bad-fg) 42%,transparent) 0%,color-mix(in srgb,var(--hsw-warn-fg) 26%,transparent) 46%,transparent 76%)}
.hsw-avatar[data-av-state="done"] .hsw-av-aura{opacity:.24}
.hsw-avatar.is-retired{opacity:.62;filter:saturate(.5)}

.hsw-feed,.hsw-members-root,.hsw-members-wrap{display:flex;min-width:0;min-height:0;flex:1;flex-direction:column;overflow:hidden}
.hsw-members-wrap{container:hsw-members / inline-size}
.hsw-density-bar{display:inline-flex;align-items:center;gap:2px;padding:2px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);flex-shrink:0}
.hsw-density-btn{min-height:24px;padding:0 7px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:10.5px;font-weight:600;cursor:pointer;transition:background-color .12s ease,color .12s ease}
.hsw-density-btn:hover{color:var(--ui-text-primary);background:var(--ui-row-hover-background)}
.hsw-density-btn.is-on{background:color-mix(in srgb,var(--ui-accent) 18%,transparent);color:var(--ui-text-primary)}
.hsw-mc-grid{display:grid;grid-template-columns:1fr;gap:6px;min-width:0}
.hsw-mc-grid.is-tiles,.hsw-team-grid.is-tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(185px,1fr));gap:6px}
.hsw-mc-grid.is-matrix,.hsw-team-grid.is-matrix{display:grid;grid-template-columns:repeat(auto-fill,minmax(56px,1fr));gap:6px}
.hsw-member-card.is-tile{padding:6px 7px;gap:7px;border-color:var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-bg-secondary) 55%,transparent)}
.hsw-matrix-cell{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;padding:6px 4px;border-radius:9px;border:1px solid var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-bg-secondary) 48%,transparent);text-align:center}
.hsw-matrix-av-ring{position:relative;display:inline-flex;align-items:center;justify-content:center;padding:2px;border-radius:10px;border:1.5px solid var(--ui-stroke-tertiary)}
.hsw-matrix-av-ring.is-live,.hsw-matrix-av-ring.is-good{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 62%,transparent)}
.hsw-matrix-av-ring.is-warn{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 68%,transparent)}
.hsw-matrix-av-ring.is-bad{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 72%,transparent)}
.hsw-matrix-dot{position:absolute;inset-inline-end:-2px;bottom:-2px}
.hsw-matrix-name{font-size:10px;line-height:1.15;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-pod-sec{display:flex;flex-direction:column;gap:5px;min-width:0}
.hsw-pod-head{padding:5px 8px;border-radius:8px;background:color-mix(in srgb,var(--ui-bg-tertiary) 60%,transparent)}
.hsw-campaign-card{display:flex;flex-direction:column;gap:8px;padding:10px 12px;border-color:color-mix(in srgb,var(--ui-accent) 32%,var(--ui-stroke-tertiary))}
.hsw-campaign-card.is-paused{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 45%,var(--ui-stroke-tertiary))}
.hsw-campaign-card.is-converged{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 45%,var(--ui-stroke-tertiary))}
.hsw-campaign-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}
.hsw-epoch-strip{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-epoch-node-wrap{display:inline-flex;align-items:center;gap:4px}
.hsw-epoch-arrow{font-size:10px}
.hsw-epoch-pill{display:inline-flex;align-items:center;gap:3px;padding:2px 7px;border-radius:999px;font-size:10.5px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary)}
.hsw-epoch-pill.is-done{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 46%,transparent);color:var(--ui-green,rgb(31,138,101))}
.hsw-epoch-pill.is-active{border-color:color-mix(in srgb,var(--ui-accent) 55%,transparent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 16%,transparent)}
.hsw-epoch-pill.is-fail{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 52%,transparent);color:var(--ui-red,rgb(207,45,86))}
.hsw-budget-gauge{display:flex;align-items:center;gap:8px;font-size:11px;min-width:0}
.hsw-budget-track{flex:1;height:5px;border-radius:999px;background:var(--ui-bg-tertiary);overflow:hidden;min-width:48px}
.hsw-budget-fill{display:block;height:100%;border-radius:999px;background:var(--ui-accent);transition:width .25s ease}
.hsw-budget-gauge.is-warn .hsw-budget-fill{background:var(--ui-yellow,#d9a441)}
.hsw-budget-gauge.is-freeze .hsw-budget-fill{background:var(--ui-red,rgb(207,45,86))}
.hsw-brief-card{display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--ui-stroke-tertiary);padding-top:6px;min-width:0}
.hsw-brief-tgl{padding:3px 2px}
.hsw-brief-body{display:flex;flex-direction:column;gap:6px;font-size:12px;min-width:0}
.hsw-brief-md{color:var(--ui-text-secondary);line-height:1.45;word-break:break-word}
.hsw-brief-ledger{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-brief-row{display:flex;align-items:center;gap:6px;font-size:11px;min-width:0}
.hsw-brief-actions{display:flex;align-items:center;justify-content:flex-end;gap:8px}
.hsw-sb-pill{display:inline-flex;align-items:center;gap:5px;min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:11px;cursor:pointer}
.hsw-sb-pill:hover{color:var(--ui-text-primary);background:var(--ui-row-hover-background)}
.hsw-v19-wrap{display:flex;flex-direction:column;gap:8px;min-width:0}
.hsw-v19-strip{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}
.hsw-v19-pack{border-color:color-mix(in srgb,var(--ui-accent) 42%,transparent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 14%,transparent)}
.hsw-audit-pill{cursor:pointer;transition:background-color .12s ease,border-color .12s ease}
.hsw-audit-pill.is-verified{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 46%,transparent);color:var(--ui-green,rgb(31,138,101));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 12%,transparent)}
.hsw-audit-pill.is-anomaly{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 52%,transparent);color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 12%,transparent)}
.hsw-approval-card{display:flex;flex-direction:column;gap:8px;padding:10px 12px;border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 46%,var(--ui-stroke-tertiary))}
.hsw-approval-head{display:flex;align-items:center;gap:6px}
.hsw-approval-list{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-approval-row{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:6px 8px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);min-width:0}
.hsw-approval-info{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0;flex:1}
.hsw-approval-tool{font-size:11.5px;font-weight:600;color:var(--ui-text-primary)}
.hsw-wt-pill{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 36%,transparent);color:var(--ui-text-secondary)}
.hsw-tabular{font-variant-numeric:tabular-nums}
.hsw-diff-wrap{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-diff-bar{display:flex;align-items:center;gap:4px;justify-content:flex-end}
.hsw-diff-mode-btn{padding:2px 8px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:11px;cursor:pointer}
.hsw-diff-mode-btn.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 16%,var(--ui-bg-tertiary))}
.hsw-diff-split{display:flex;flex-direction:column;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;overflow:auto;background:var(--ui-bg-secondary);font-family:var(--ui-font-mono,monospace);font-size:11.5px;line-height:1.45}
.hsw-diff-split-row{display:grid;grid-template-columns:1fr;min-width:0}
@media (min-width:720px){.hsw-diff-split-row{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}
.hsw-diff-split-cell{padding:1px 8px;white-space:pre-wrap;word-break:break-word;border-inline-end:1px solid var(--ui-stroke-tertiary)}
.hsw-diff-split-cell.is-empty{opacity:.45}
.hsw-diff-split-meta{padding:2px 8px;background:var(--ui-bg-tertiary)}
.hsw-cmp-wrap{display:flex;flex-direction:column;gap:8px;width:100%;min-width:0}
.hsw-cmp-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.hsw-cmp-slider{flex:1 1 120px;min-width:0;accent-color:var(--ui-accent)}
.hsw-cmp-stage{position:relative;display:inline-block;max-width:100%;overflow:hidden;border-radius:8px;border:1px solid var(--ui-stroke-tertiary)}
.hsw-cmp-base{display:block;max-width:100%;height:auto}
.hsw-cmp-over{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;pointer-events:none}
.hsw-cmp-divider{position:absolute;top:0;bottom:0;width:2px;background:var(--ui-accent);pointer-events:none}
.hsw-ws-steer-btn{display:inline-flex;align-items:center;min-height:24px;padding:2px 7px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:10.5px;cursor:pointer;white-space:nowrap}
.hsw-ws-steer-btn:hover,.hsw-ws-steer-btn.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-ws-steer-btn.is-paused{border-color:var(--ui-yellow,#d9a441);color:var(--hsw-warn-fg)}
.hsw-pod-whisper-row{display:flex;align-items:center;gap:6px;margin-top:4px;min-width:0}
.hsw-pod-whisper-in{flex:1 1 120px;min-width:0;padding:4px 8px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);color:var(--ui-text-primary);font-size:11.5px;outline:none}
.hsw-pod-whisper-in:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-1px}
.hsw-pod-note{font-size:11px;margin-top:2px}
.hsw-replay-strip{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:4px 10px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);font-size:11.5px}
.hsw-fork-form{display:flex;align-items:center;gap:6px;flex:1 1 180px;min-width:0}
.hsw-flame-wrap{display:flex;flex-direction:column;gap:6px;padding:10px;min-width:0;overflow:auto;height:100%}
.hsw-flame-empty{padding:20px;text-align:center;font-size:12px}
.hsw-flame-row{display:flex;flex-direction:column;gap:4px;padding:6px 8px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-tertiary);text-align:start;cursor:pointer;min-width:0}
.hsw-flame-row.is-critical{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,var(--ui-stroke-tertiary))}
.hsw-flame-meta{display:flex;align-items:center;gap:6px;min-width:0}
.hsw-flame-name{font-size:12px;font-weight:600;color:var(--ui-text-primary);flex:1 1 auto;min-width:0}
.hsw-flame-crit-tag{padding:1px 6px;border-radius:999px;font-size:10px;font-weight:600;border:1px solid var(--ui-yellow,#d9a441);color:var(--hsw-warn-fg)}
.hsw-flame-nums{font-size:11px;color:var(--ui-text-secondary);flex:none}
.hsw-flame-track{height:6px;border-radius:999px;background:var(--ui-bg-secondary);overflow:hidden}
.hsw-flame-fill{height:100%;border-radius:999px;background:var(--ui-accent)}
.hsw-flame-row.is-critical .hsw-flame-fill{background:var(--ui-yellow,#d9a441)}
.hsw-rubric-card{display:flex;flex-direction:column;gap:4px;margin-top:6px;padding:6px 8px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);min-width:0}
.hsw-rubric-row{display:grid;grid-template-columns:minmax(0,1.2fr) auto minmax(48px,1fr) auto;align-items:center;gap:6px;font-size:11px}
.hsw-rubric-axis{color:var(--ui-text-primary);min-width:0}
.hsw-rubric-pill{padding:1px 5px;border-radius:4px;font-size:10px;font-weight:700}
.hsw-rubric-pill.is-pass{color:var(--ui-green,rgb(31,138,101));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 14%,transparent)}
.hsw-rubric-pill.is-fail{color:var(--ui-red,rgb(217,74,74));background:color-mix(in srgb,var(--ui-red,rgb(217,74,74)) 14%,transparent)}
.hsw-rubric-bar{height:5px;border-radius:999px;background:var(--ui-bg-tertiary);overflow:hidden}
.hsw-rubric-fill{height:100%;border-radius:999px}
.hsw-rubric-fill.is-pass{background:var(--ui-green,rgb(31,138,101))}
.hsw-rubric-fill.is-fail{background:var(--ui-red,rgb(217,74,74))}
@container hsw-members (min-width: 560px){ .hsw-mc-grid.is-cards{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px} }
.hsw-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:6px 8px;padding:10px 14px 6px}
.hsw-search-wrap{flex:1 1 160px;min-width:0}
.hsw-search{width:100%;background:var(--hsw-sink-2);border:1px solid var(--ui-stroke-tertiary);border-radius:8px;padding:4px 10px}
.hsw-search input{background:transparent;border:0;color:var(--ui-text-primary);font-size:.74rem;outline:none}
.hsw-filter-btn{position:relative;display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--hsw-sink-2);color:var(--ui-text-secondary);font-size:.9rem;cursor:pointer;flex:none}
.hsw-filter-btn:hover,.hsw-filter-btn.is-on{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-filter-dot{position:absolute;top:5px;inset-inline-end:5px;width:5px;height:5px;border-radius:50%;background:var(--ui-accent)}
.hsw-filter-bar{display:flex;flex-direction:column;gap:6px;padding:6px 14px 8px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1)}
.hsw-filter-group{display:flex;align-items:center;flex-wrap:wrap;gap:5px}
.hsw-filter-label{font-size:.64rem;text-transform:uppercase;letter-spacing:.05em;color:var(--ui-text-quaternary);margin-inline-end:4px}
.hsw-filter-pill{padding:2px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.68rem;cursor:pointer;transition:background-color .12s ease,color .12s ease,border-color .12s ease,opacity .12s ease}
.hsw-filter-pill:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-filter-pill.is-on{background:var(--ui-accent);border-color:var(--ui-accent);color:var(--ui-bg-base,var(--hsw-chip-bg-mix));font-weight:600}
.hsw-filter-pill:disabled,.hsw-filter-pill.is-disabled{opacity:.44;cursor:default;filter:saturate(.4)}

.hsw-feed-scroll-wrap{position:relative;display:flex;flex:1;min-height:0;flex-direction:column}
.hsw-feed-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:10px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none;padding:8px 14px 48px}
.hsw-feed-content{display:flex;flex-direction:column;gap:10px;min-width:0}
.hsw-lane-content{display:flex;flex-direction:column;gap:8px;min-width:0}
.hsw-load-older-wrap{display:flex;justify-content:center;padding:2px 0 4px}
.hsw-load-older{height:22px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--hsw-sink-2);color:var(--ui-text-tertiary);font-size:.65rem;cursor:pointer}
.hsw-load-older:hover:not(:disabled){border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-load-older:disabled{opacity:.6;cursor:default}
.hsw-board-card{display:flex;align-items:flex-start;gap:10px;min-width:0;max-width:100%;overflow-x:clip;overflow-y:visible;padding:8px 10px;border-radius:10px;border:1px solid transparent;content-visibility:auto;contain-intrinsic-size:auto 76px;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1),background-color .1s ease,border-color .1s ease}
.hsw-board-card:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-tertiary)}
.hsw-board-card.is-need_decision{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 5%,transparent)}
.hsw-board-card.is-highlighted{border-color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 10%,transparent)}
.hsw-board-main{display:flex;flex-direction:column;gap:4px;flex:1;min-width:0}
.hsw-feed-meta{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:.74rem}
.hsw-feed-from{font-weight:650;color:var(--ui-text-primary)}
.hsw-feed-to{font-size:.7rem;color:var(--ui-text-tertiary)}
.hsw-chip{max-width:100%;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 6px;border-radius:4px;background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-tertiary);font-size:.6rem;letter-spacing:.02em;text-transform:uppercase;color:var(--ui-text-tertiary)}
.hsw-chip.is-kind-need_decision{color:var(--hsw-warn-fg);border-color:color-mix(in srgb,var(--hsw-warn-fg) 35%,transparent)}
.hsw-chip.is-kind-steer{color:var(--hsw-blue-fg)}
.hsw-chip.is-kind-verdict{color:var(--hsw-good-fg)}
.hsw-chip.is-kind-fail{color:var(--hsw-bad-fg);border-color:color-mix(in srgb,var(--hsw-bad-fg) 40%,transparent)}
.hsw-chip.is-kind-woke{color:var(--hsw-good-fg);border-color:color-mix(in srgb,var(--hsw-good-fg) 32%,transparent)}
.hsw-feed-time{font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-feed-body-text{font-size:.75rem;line-height:1.48;color:var(--ui-text-secondary);word-break:break-word}
.hsw-board-actions{display:flex;align-items:center;gap:12px;margin-top:4px}
.hsw-link{border:0;background:transparent;color:var(--ui-accent);font-size:.68rem;cursor:pointer;padding:0}
.hsw-link:hover{text-decoration:underline}

.hsw-md{display:flex;flex-direction:column;gap:4px}
.hsw-md-p{margin:0}
.hsw-md-h{font-weight:650;color:var(--ui-text-primary);margin:2px 0 0}
.hsw-md-bold{font-weight:650;color:var(--ui-text-primary)}
.hsw-md-code{font-family:var(--dt-font-mono,monospace);font-size:.69rem;padding:1px 5px;border-radius:4px;background:var(--ui-bg-quaternary);border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-primary)}
.hsw-md-pre{margin:2px 0;padding:6px 8px;border-radius:6px;background:var(--hsw-sink-2);border:1px solid var(--ui-stroke-tertiary);font-family:var(--dt-font-mono,monospace);font-size:.69rem;max-width:100%;overflow-x:auto;color:var(--ui-text-secondary)}
.hsw-md-list{margin:2px 0;padding-inline-start:16px;display:flex;flex-direction:column;gap:2px}
.hsw-md-mention{color:var(--ui-text-primary);font-weight:550}
.hsw-md-seq{font-family:var(--dt-font-mono,monospace);font-size:.69rem;color:var(--ui-text-secondary)}

.hsw-group-head{display:flex;align-items:center;gap:6px;padding:2px 2px 4px}
.hsw-group-toggle{display:flex;align-items:center;gap:6px;width:100%;padding:4px 2px;border:0;background:transparent;cursor:pointer;text-align:start}
.hsw-group-toggle:hover .hsw-section-label-inline{color:var(--ui-text-secondary)}
.hsw-member-card{position:relative;display:flex;align-items:center;gap:9px;width:100%;min-width:0;max-width:100%;padding:6px 8px;border:1px solid transparent;border-radius:10px;background:transparent;text-align:start;cursor:pointer;container:hsw-card / inline-size;overflow-x:clip;overflow-y:visible;transition:background-color .1s ease,border-color .1s ease}
.hsw-member-card:hover,.hsw-member-card.is-selected{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-tertiary)}
.hsw-member-card.is-retired{opacity:.78}
.hsw-member-card>.hsw-avatar{border-radius:10px;align-self:center}
.hsw-member-body{display:flex;flex-direction:column;gap:2px;flex:1;min-width:0;overflow:visible}
.hsw-member-top{display:flex;flex-direction:column;align-items:stretch;gap:2px;min-width:0;overflow:visible}
.hsw-member-name{font-size:.72rem;font-weight:650;line-height:1.15;color:var(--ui-text-primary);white-space:nowrap;flex:0 1 auto;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.hsw-member-state{display:inline-flex;align-items:center;gap:3.5px;padding:0 5px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:.58rem;font-weight:550;line-height:1.35;color:var(--ui-text-tertiary);white-space:nowrap;flex:0 1 auto;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.hsw-member-state.is-good{color:var(--hsw-good-fg);border-color:color-mix(in srgb,var(--hsw-good-fg) 32%,transparent)}
.hsw-member-state.is-review{color:var(--hsw-info-fg);border-color:color-mix(in srgb,var(--hsw-info-fg) 35%,transparent)}
.hsw-member-state.is-parked{color:var(--ui-text-secondary)}
.hsw-member-state.is-warn{color:var(--hsw-warn-fg);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-member-state.is-bad{color:var(--hsw-bad-fg);border-color:color-mix(in srgb,var(--hsw-bad-fg) 35%,transparent)}
.hsw-member-state.is-muted{color:var(--ui-text-tertiary)}
.hsw-member-obj{font-size:.62rem;line-height:1.25;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1 1 80px}
.hsw-member-meta{display:inline-flex;align-items:center;flex-wrap:wrap;gap:1px;flex:0 1 auto;min-width:0;max-width:100%;font-size:.59rem;line-height:1.25;color:var(--ui-text-tertiary);overflow:visible}
.hsw-member-preview{font-size:.6rem;line-height:1.25;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-member-foot-row{display:flex;align-items:center;flex-wrap:wrap;gap:3px 5px;min-width:0;max-width:100%}
.hsw-member-card .hsw-mascot-studio-btn{width:18px;height:18px;font-size:.62rem;border-radius:4px}
.hsw-member-card .hsw-av-bubble{height:16px;padding:0 5px;gap:3px;font-size:.56rem}
.hsw-member-card .hsw-av-bubble-dots>span{width:2.5px;height:2.5px}
.hsw-member-card .hsw-lock-pill{padding:0 4px;gap:2.5px;font-size:.57rem;border-radius:4px}
.hsw-member-card .hsw-spark-wrap{width:28px;height:10px}
.hsw-member-card .hsw-activity-pill{padding:1px 5px;gap:4px;font-size:.59rem;line-height:1.2;border-radius:5px}
.hsw-member-card .hsw-badge-chip{height:15px;padding:0 4.5px;gap:2.5px;font-size:.53rem}
.hsw-member-card .hsw-eq-bars{height:8px;gap:1px}
.hsw-member-card .hsw-eq-bar{width:1.5px;height:8px}

.hsw-drawer{display:flex;min-width:0;max-width:100%;min-height:0;flex:1;flex-direction:column;background:color-mix(in srgb,var(--ui-bg-chrome) 92%,var(--hsw-chip-bg-mix));container:hsw-drawer / inline-size;overflow:hidden}
.hsw-drawer-head{display:flex;align-items:center;gap:6px 8px;min-width:0;max-width:100%;padding:5px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);overflow:visible;flex:none}
.hsw-drawer-ident{display:flex;flex-direction:column;min-width:0;flex:1 1 220px}
.hsw-drawer-title-row{display:flex;align-items:center;gap:7px;min-width:0;flex-wrap:wrap}
.hsw-drawer-meta{display:inline-flex;align-items:center;flex-wrap:wrap;gap:8px;flex:0 1 auto;min-width:0;max-width:100%;overflow:visible}
.hsw-drawer-actions{display:inline-flex;align-items:center;gap:4px;flex:none}
.hsw-lane-name{font-size:.8rem;font-weight:650;color:var(--ui-text-primary);min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-drawer-obj{font-size:.7rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-retire-btn{flex:none;min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-retire-btn:hover:not(:disabled){border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 45%,transparent);color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 10%,transparent)}
.hsw-retire-btn:disabled{opacity:.45;cursor:default}
.hsw-lane-bar{display:flex;align-items:center;gap:8px;padding:4px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);flex:none}
.hsw-lane-tab-cnt{margin-inline-start:5px;font-family:var(--dt-font-mono,monospace);font-size:.62rem;color:var(--ui-text-tertiary)}
.hsw-lane-toggles{display:inline-flex;align-items:center;gap:4px}
.hsw-drawer-chrome-strip{display:flex;flex-direction:column;flex:0 1 auto;min-height:0}
.hsw-drawer-chrome-strip.is-expanded{flex:0 1 auto;min-height:36px;max-height:min(116px,34%);overflow-y:auto;overscroll-behavior:contain;position:relative;z-index:2}
.hsw-drawer-tasks{display:flex;flex-direction:column;gap:4px;padding:3px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);flex:none}
.hsw-drawer-tasks-toggle{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0;max-width:100%;border:0;background:transparent;padding:0;cursor:pointer;text-align:start}
.hsw-drawer-tasks-list{display:flex;flex-wrap:wrap;gap:4px;max-height:64px;overflow-y:auto;overscroll-behavior:contain}
.hsw-task-pill{display:inline-flex;align-items:center;gap:5px;padding:2px 7px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);font-size:.66rem;color:var(--ui-text-secondary)}
.hsw-drawer-claims{display:flex;align-items:center;flex-wrap:wrap;gap:4px 6px;padding:3px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);flex:none}
.hsw-drawer-claims.is-expanded{max-height:68px;overflow-y:auto;overscroll-behavior:contain;align-items:flex-start}
.hsw-drawer-claims .hsw-lock-pill{max-width:min(185px,100%)}
.hsw-lock-more-btn{appearance:none;display:inline-flex;align-items:center;min-height:20px;padding:1px 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font:inherit;font-size:.62rem;font-weight:600;cursor:pointer;white-space:nowrap}
.hsw-lock-more-btn:hover{border-color:var(--ui-accent);color:var(--ui-text-primary);background:var(--ui-row-hover-background)}
.hsw-lock-more-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-say{display:flex;align-items:center;gap:6px;padding:5px 12px;border-top:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);flex:none}
.hsw-say.is-archived{justify-content:center;padding:6px 12px}
.hsw-say-archived{font-size:.69rem;color:var(--ui-text-quaternary)}
.hsw-say-input{flex:1;min-width:0;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--hsw-sink-3);color:var(--ui-text-primary);font-size:.72rem}
.hsw-say-input:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-say-send{flex:none;height:26px;padding:0 11px;border:0;border-radius:6px;background:var(--ui-accent);color:var(--ui-bg-base,var(--hsw-chip-bg-mix));font-size:.7rem;font-weight:650;cursor:pointer}
.hsw-say-send.is-wake{background:var(--ui-green,rgb(31,138,101));color:var(--ui-text-primary)}
.hsw-say-send:disabled{opacity:.45;cursor:default}
.hsw-say-state{flex:none;font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-lane-scroll-wrap{position:relative;display:flex;flex:1;min-height:0;flex-direction:column}
.hsw-drawer>.hsw-lane-scroll-wrap{flex:1 1 0%;min-height:clamp(80px,24%,180px);overflow:hidden}
[data-hsw-placement="sidecar"] .hsw-drawer>.hsw-lane-scroll-wrap{min-height:180px}
.hsw-lane-body{display:flex;min-height:0;flex:1;flex-direction:column;gap:8px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none;padding:10px 14px 48px}
.hsw-lane-sentinel{height:1px;width:100%;flex:none;pointer-events:none}
.hsw-lane-loading{padding:18px 12px;text-align:center;font-size:.73rem;color:var(--ui-text-tertiary)}
.hsw-lane-footer{position:absolute;inset-inline-end:14px;bottom:10px;inset-inline-start:auto;z-index:8;display:flex;justify-content:flex-end;align-items:center;padding:0;border:0;background:transparent;pointer-events:none}
.hsw-jump-latest{pointer-events:auto;height:26px;padding:0 11px;border:1px solid color-mix(in srgb,var(--ui-accent) 42%,var(--ui-stroke-secondary));border-radius:999px;background:color-mix(in srgb,var(--ui-bg-elevated) 92%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);font-size:.67rem;font-weight:600;cursor:pointer;backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);box-shadow:0 4px 14px rgba(0,0,0,.42);transition:border-color .14s ease,color .14s ease,transform .14s ease}
.hsw-jump-latest:hover{border-color:var(--ui-accent);color:var(--ui-accent);transform:translateY(-1px)}
.hsw-commentary{display:flex;flex-direction:column;min-width:0;max-width:100%;border-inline-start:2px solid var(--ui-stroke-tertiary);padding-inline-start:8px;opacity:.78;transition:opacity .15s ease,border-color .15s ease}
.hsw-commentary:hover,.hsw-commentary.is-open{opacity:1;border-inline-start-color:var(--ui-stroke-secondary)}
.hsw-commentary-head{display:flex;align-items:center;gap:6px;width:100%;min-width:0;padding:3px 4px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.7rem;text-align:start;cursor:pointer}
.hsw-commentary-head:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-commentary-tag{flex:none;padding:0 5px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);font-size:.59rem;font-weight:600;color:var(--ui-text-tertiary);text-transform:uppercase;letter-spacing:.03em}
.hsw-commentary-preview{flex:1 1 80px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);font-size:.69rem}
.hsw-commentary-ts{flex:none;font-size:.63rem}
.hsw-commentary-body{display:flex;flex-direction:column;gap:4px;margin-top:4px;padding:6px 8px;border-radius:6px;background:var(--hsw-sink-2);border:1px solid var(--ui-stroke-tertiary);font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-commentary-text{min-width:0;word-break:break-word}
.hsw-drawer-artifacts{display:flex;flex-direction:column;gap:4px;padding:3px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1);flex:none}
.hsw-drawer-artifacts-body{max-height:92px;overflow-y:auto;overscroll-behavior:contain;min-width:0}
.hsw-tool-burst-toggle{appearance:none;display:inline-flex;align-items:center;gap:5px;align-self:flex-start;min-height:22px;padding:2px 9px;border:1px dashed var(--ui-stroke-secondary);border-radius:6px;background:var(--hsw-sink-1);color:var(--ui-text-secondary);font:inherit;font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-tool-burst-toggle:hover{border-color:var(--ui-accent);color:var(--ui-text-primary);background:var(--ui-row-hover-background)}
.hsw-tool-burst-toggle:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-unit-controls{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-unit-btn{flex:none;min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.66rem;font-weight:550;cursor:pointer}
.hsw-unit-btn:hover:not(:disabled){border-color:var(--ui-accent);color:var(--ui-accent)}
.hsw-unit-btn.is-resume{border-color:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bd-mix),transparent);color:var(--hsw-good-fg)}
.hsw-unit-btn:disabled{opacity:.45;cursor:default}
.hsw-unit-feedback{font-size:.64rem;color:var(--ui-accent);white-space:nowrap}
.hsw-triage-bar{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0;max-width:100%}
.hsw-triage-pill{display:inline-flex;align-items:center;gap:4px;min-height:24px;padding:0 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--hsw-sink-2);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer;min-width:0;transition:border-color .12s ease,color .12s ease,opacity .12s ease}
.hsw-triage-pill:hover:not(:disabled){border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-triage-pill:disabled,.hsw-triage-pill.is-disabled{opacity:.44;cursor:default;filter:saturate(.4)}
.hsw-triage-pill.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 12%,var(--hsw-sink-2))}
.hsw-triage-pill.is-attn.is-on{border-color:var(--hsw-warn-fg);color:var(--hsw-warn-fg)}
.hsw-triage-pill.is-act.is-on{border-color:var(--hsw-good-fg);color:var(--hsw-good-fg)}
.hsw-triage-cnt{font-size:.62rem;opacity:.85}
.hsw-spark-wrap{display:inline-flex;align-items:center;flex:none;width:36px;height:12px;color:var(--ui-accent);opacity:.88}
.hsw-spark-wrap.is-good{color:var(--hsw-good-fg)}
.hsw-spark-wrap.is-warn{color:var(--hsw-warn-fg)}
.hsw-spark-wrap.is-bad{color:var(--hsw-bad-fg)}
.hsw-section.is-dense{gap:4px}
.hsw-member-card.is-compact{padding:5px 7px;gap:7px}
.hsw-esc-card{display:flex;flex-direction:column;gap:5px;min-width:0;max-width:100%;padding:5px 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--hsw-sink-1)}
.hsw-esc-row{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}
.hsw-esc-actions{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;flex:0 1 auto;margin-inline-start:auto}
.hsw-esc-btn{min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.65rem;font-weight:600;cursor:pointer}
.hsw-esc-btn.is-approve:hover:not(:disabled){border-color:color-mix(in srgb,var(--hsw-good-fg) 60%,transparent);color:var(--hsw-good-fg)}
.hsw-esc-btn.is-dismiss:hover:not(:disabled){border-color:color-mix(in srgb,var(--hsw-warn-fg) 60%,transparent);color:var(--hsw-warn-fg)}
.hsw-esc-btn.is-cancel:hover:not(:disabled){border-color:color-mix(in srgb,var(--hsw-bad-fg) 62%,transparent);color:var(--hsw-bad-fg)}
.hsw-esc-btn.is-done{opacity:.68;cursor:default}
.hsw-esc-reply-row{display:flex;align-items:center;gap:5px;min-width:0}
.hsw-diff-block{margin:4px 0;padding:5px 0;overflow-x:auto;max-width:100%;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--hsw-sink-3);font-family:var(--dt-font-mono,monospace);font-size:.68rem;line-height:1.42}
.hsw-diff-code{display:flex;flex-direction:column;min-width:max-content}
.hsw-diff-line{display:block;padding:0 9px;white-space:pre;color:var(--ui-text-secondary)}
.hsw-diff-line.is-add{color:var(--hsw-good-fg);background:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-diff-line.is-del{color:var(--hsw-bad-fg);background:color-mix(in srgb,var(--hsw-bad-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-diff-line.is-hunk{color:var(--hsw-info-fg);background:color-mix(in srgb,var(--hsw-info-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-diff-line.is-meta{color:var(--ui-text-tertiary)}
.hsw-attach-strip-wrap{display:flex;flex-direction:column;gap:6px;margin-top:6px;min-width:0;max-width:100%}
.hsw-attach-strip{display:flex;align-items:stretch;flex-wrap:wrap;gap:6px;min-width:0;max-width:100%}
.hsw-attach-thumb{display:flex;flex-direction:column;width:112px;max-width:100%;flex:0 1 auto;padding:3px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--hsw-sink-2);cursor:pointer;text-align:start;min-width:0}
.hsw-attach-thumb:hover{border-color:var(--ui-accent)}
.hsw-attach-frame{width:100%;aspect-ratio:16/10;border-radius:4px;overflow:hidden;background:var(--hsw-frame-tint);display:flex;align-items:center;justify-content:center}
.hsw-attach-img{width:100%;height:100%;object-fit:cover;display:block}
.hsw-attach-placeholder{font-size:.82rem;color:var(--ui-text-quaternary)}
.hsw-attach-cap{display:flex;align-items:center;gap:4px;margin-top:3px;font-size:.63rem;color:var(--ui-text-secondary);min-width:0}
.hsw-file-chip{display:inline-flex;align-items:center;gap:5px;max-width:100%;min-width:0;height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--hsw-sink-2);color:var(--ui-text-secondary);font-size:.67rem;cursor:pointer}
.hsw-file-chip:hover,.hsw-file-chip.is-open{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-file-chip.is-diff{border-color:color-mix(in srgb,var(--hsw-info-fg) 35%,transparent)}
.hsw-file-ico,.hsw-file-bytes,.hsw-file-caret{flex:none}
.hsw-file-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-file-preview{display:flex;flex-direction:column;gap:5px;padding:7px 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--hsw-sink-2);min-width:0;max-width:100%}
.hsw-file-preview-head{display:flex;align-items:center;gap:6px;font-size:.68rem;min-width:0}
.hsw-file-preview-msg{font-size:.68rem;padding:4px 0}
.hsw-attach-pre{margin:0;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:var(--dt-font-mono,monospace);font-size:.68rem;line-height:1.4;color:var(--ui-text-secondary)}
.hsw-lightbox{position:fixed;inset:0;z-index:9999;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,.78);backdrop-filter:blur(4px)}
.hsw-lightbox-card{display:flex;flex-direction:column;max-width:min(92vw,880px);max-height:88vh;min-width:0;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-elevated) 94%,var(--hsw-chip-bg-mix));overflow:hidden;box-shadow:0 16px 48px rgba(0,0,0,.65)}
.hsw-lightbox-head{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);font-size:.73rem;min-width:0}
.hsw-lightbox-body{display:flex;align-items:center;justify-content:center;flex:1;min-height:120px;overflow:auto;padding:12px;background:var(--hsw-sink-3)}
.hsw-lightbox-img{max-width:100%;max-height:72vh;object-fit:contain;border-radius:6px;display:block}
.hsw-lightbox-cap{padding:7px 12px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.7rem;color:var(--ui-text-secondary)}
.hsw-composer-btn{display:inline-flex;align-items:center;gap:5px;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.71rem;font-weight:550;cursor:pointer;transition:background-color .12s ease,color .12s ease,border-color .12s ease}
.hsw-composer-btn:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-composer-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-elapsed{flex:none;font-family:var(--dt-font-mono,monospace);font-variant-numeric:tabular-nums;font-size:.66rem;color:var(--ui-text-tertiary)}
.hsw-act-elapsed{opacity:.9}
.hsw-thinking-block{display:flex;flex-direction:column;min-width:0;max-width:100%;border-inline-start:2px solid var(--ui-stroke-secondary);padding-inline-start:8px;opacity:.92;transition:opacity .15s ease,border-color .15s ease}
.hsw-thinking-block:hover,.hsw-thinking-block.is-open,.hsw-thinking-block.is-streaming{opacity:1}
.hsw-thinking-block.is-streaming{border-inline-start-color:var(--ui-accent)}
.hsw-thinking-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px;width:100%;min-width:0;padding:3px 4px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.71rem;text-align:start;cursor:pointer}
.hsw-thinking-head:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-thinking-ico{font-size:.7rem;color:var(--ui-accent);flex:none}
.hsw-thinking-title{font-weight:600;flex:0 1 auto;min-width:0}
.hsw-think-shimmer{animation:hsw-pulse 1.5s ease-in-out infinite}
.hsw-thinking-preview{flex:1 1 100px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);font-size:.69rem}
.hsw-thinking-body{display:flex;flex-direction:column;gap:4px;margin-top:4px;padding:6px 8px;border-radius:6px;background:var(--hsw-sink-2);border:1px solid var(--ui-stroke-tertiary);font-size:.72rem;color:var(--ui-text-secondary)}
.hsw-thinking-foot{display:flex;justify-content:flex-end}

.hsw-tool-run{display:flex;flex-direction:column;gap:4px;padding:4px 0;min-width:0}
.hsw-tool-card{display:flex;flex-direction:column;min-width:0;max-width:100%;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--hsw-sink-2);overflow:hidden;content-visibility:auto;contain-intrinsic-size:auto 32px;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1)}
.hsw-tool-card.is-running{border-color:color-mix(in srgb,var(--ui-accent) 45%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--ui-accent) 5%,var(--hsw-sink-2))}
.hsw-tool-card.is-err{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 40%,var(--ui-stroke-tertiary))}
.hsw-tool-card-head{display:flex;align-items:center;gap:6px;width:100%;min-width:0;padding:5px 8px;border:0;background:transparent;color:var(--ui-text-secondary);font-size:.71rem;text-align:start;cursor:pointer}
.hsw-tool-card-head:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-tool-spin{flex:none;color:var(--ui-accent)}
.hsw-tool-status{flex:none;font-size:.68rem;font-weight:700}
.hsw-tool-status.is-ok{color:var(--ui-green,rgb(31,138,101))}
.hsw-tool-status.is-err{color:var(--ui-red,rgb(207,45,86))}
.hsw-tool-title{font-weight:600;color:var(--ui-text-primary);flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tool-preview{flex:1 1 60px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);font-size:.68rem}
.hsw-tool-badge{flex:none;padding:0 5px;border-radius:4px;font-size:.61rem;font-weight:600}
.hsw-tool-badge.is-write{color:var(--hsw-good-fg);border:1px solid color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bd-mix),transparent);background:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-tool-exit{flex:none;padding:0 5px;border-radius:4px;font-size:.62rem;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary)}
.hsw-tool-exit.is-err{color:var(--ui-red,rgb(207,45,86))}
.hsw-tool-dur,.hsw-tool-caret{flex:none}
.hsw-tool-card-body{display:flex;flex-direction:column;gap:6px;padding:6px 8px;border-top:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2)}
.hsw-tool-sec{display:flex;flex-direction:column;gap:3px}
.hsw-tool-sec-head{display:flex;align-items:center;justify-content:space-between}
.hsw-tool-sec-lbl{font-size:.6rem;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--ui-text-quaternary)}
.hsw-tool-sec-lbl.is-err{color:var(--ui-red,rgb(207,45,86))}
.hsw-tool-pre{margin:0;padding:6px 8px;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:var(--dt-font-mono,monospace);font-size:.69rem;line-height:1.4;color:var(--ui-text-secondary);background:var(--hsw-sink-2);border:1px solid var(--ui-stroke-tertiary);border-radius:6px}
.hsw-tool-pre.is-err{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 35%,var(--ui-stroke-tertiary))}

.hsw-turn-sys{display:flex;flex-direction:column;gap:4px}
.hsw-turn-sys-head{display:flex;align-items:center;gap:6px;width:100%;padding:3px 6px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-tertiary);font-size:.69rem;text-align:start;cursor:pointer}
.hsw-turn-sys-head:hover{background:var(--ui-row-hover-background)}
.hsw-turn-user{display:flex;flex-direction:column;gap:4px;padding:7px 10px;border-radius:9px;background:color-mix(in srgb,var(--ui-accent) 9%,var(--ui-bg-tertiary));border:1px solid color-mix(in srgb,var(--ui-accent) 24%,var(--ui-stroke-tertiary));transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1)}
.hsw-turn-user-meta{display:flex;align-items:center;gap:6px;font-size:.65rem}
.hsw-turn-user-tag{font-weight:650;color:var(--ui-accent);text-transform:uppercase;letter-spacing:.04em}
.hsw-turn-user-body{font-size:.74rem;line-height:1.45;color:var(--ui-text-primary);word-break:break-word}
.hsw-turn-prose{display:flex;flex-direction:column;gap:3px;padding:2px 2px;transition:opacity .18s cubic-bezier(.22,1,.36,1),transform .18s cubic-bezier(.22,1,.36,1)}
.hsw-turn-prose-body{font-size:.76rem;line-height:1.5;color:var(--ui-text-primary);word-break:break-word}
.hsw-stream-pre{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:inherit;line-height:inherit;color:inherit}
.hsw-turn-prose-meta{display:flex;align-items:center;justify-content:flex-end;gap:8px;opacity:.6;transition:opacity .15s ease}
.hsw-turn-prose:hover .hsw-turn-prose-meta{opacity:1}
.hsw-copy-fallback{border:0;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;cursor:pointer;padding:0 4px;border-radius:4px}
.hsw-copy-fallback:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-dither-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--ui-accent);animation:hsw-pulse 1.2s ease-in-out infinite;vertical-align:middle}
.hsw-dither-dot.is-inline{margin-inline-start:5px}

.hsw-item-caret{flex:none;opacity:.5}
.hsw-deliv-list{display:flex;flex-direction:column;gap:4px}
.hsw-deliv-row{display:flex;flex-direction:column;gap:4px}
.hsw-ws-files-link{margin-inline-start:auto}

.hsw-freeze-badge{padding:1px 6px;border-radius:4px;background:var(--ui-yellow,#d9a441);color:var(--hsw-fg-on-accent);font-size:.6rem;font-weight:700;text-transform:uppercase}

.hsw-graph{display:flex;flex-direction:column;min-width:0;min-height:0;flex:1;padding:8px 12px 6px;gap:6px;overflow:visible}
.hsw-graph-scrubber{display:flex;align-items:center;gap:8px;min-height:26px;min-width:0}
.hsw-scrub-btns{display:inline-flex;align-items:center;gap:2px;flex:none}
.hsw-scrub-btn{display:inline-flex;align-items:center;justify-content:center;min-width:24px;min-height:24px;padding:0 5px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font-size:.66rem;font-weight:600;cursor:pointer}
.hsw-scrub-btn:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-scrub-btn.is-play{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-tertiary)}
.hsw-scrub-btn.is-play.is-on{background:color-mix(in srgb,var(--ui-accent) 22%,var(--ui-bg-tertiary));color:var(--ui-accent)}
.hsw-scrub-btn:disabled{opacity:.35;cursor:default}
.hsw-scrub-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

.hsw-scrubber-track{position:relative;flex:1;min-width:0;height:20px;display:flex;align-items:center;cursor:pointer;touch-action:none;overflow:hidden;direction:ltr}
.hsw-scrubber-track.is-disabled{opacity:.45;cursor:default}
.hsw-scrubber-track:focus-visible{outline:2px solid var(--ui-accent);border-radius:4px}
.hsw-scrubber-rail{width:100%;height:3px;border-radius:999px;background:var(--ui-bg-quaternary)}
.hsw-scrubber-fill{position:absolute;inset-inline-start:0;width:100%;height:3px;border-radius:999px;background:var(--ui-text-primary);transform-origin:left center;pointer-events:none}
[dir="rtl"] .hsw-scrubber-fill{transform-origin:right center}
.hsw-scrubber-track[dir="ltr"] .hsw-scrubber-fill{transform-origin:left center}
.hsw-scrubber-tick{position:absolute;top:50%;width:5px;height:5px;border-radius:50%;background:var(--ui-yellow,#d9a441);transform:translate(-50%,-50%);pointer-events:none;opacity:.85}
.hsw-scrubber-thumb-pos{position:absolute;top:50%;inset-inline-start:0;width:0;height:0;pointer-events:none}
.hsw-scrubber-thumb{position:absolute;top:0;inset-inline-start:0;width:10px;height:10px;border-radius:50%;background:var(--ui-text-primary);border:2px solid var(--ui-bg-elevated);transform:translate(-50%,-50%);box-shadow:0 0 0 1px var(--ui-stroke-primary);pointer-events:none}

.hsw-live-btn{display:inline-flex;align-items:center;gap:5px;min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-secondary);color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer;flex:none}
.hsw-live-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-live-btn.is-live{color:var(--ui-green);border-color:color-mix(in srgb,var(--ui-green) 35%,transparent)}
.hsw-live-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary)}
.hsw-live-btn.is-live .hsw-live-dot{background:var(--ui-green)}

.hsw-graph-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;overflow:visible}
.hsw-graph-stats{font-size:.68rem;color:var(--ui-text-tertiary)}
.hsw-graph-controls{display:inline-flex;align-items:center;gap:6px;margin-inline-start:auto}
.hsw-seg{display:inline-flex;align-items:center;padding:2px;border-radius:7px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary)}
.hsw-seg-btn{min-height:24px;padding:0 9px;border:0;border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.66rem;font-weight:550;cursor:pointer;transition:color .12s ease,background-color .12s ease,opacity .12s ease}
.hsw-seg-btn:hover:not(:disabled){color:var(--ui-text-secondary)}
.hsw-seg-btn.is-on{background:var(--ui-bg-elevated);color:var(--ui-text-primary);box-shadow:0 1px 2px rgba(0,0,0,.22)}
.hsw-seg-btn:disabled,.hsw-seg-btn.is-disabled{opacity:.44;cursor:default;filter:saturate(.4)}
.hsw-graph-pill{height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.66rem;cursor:pointer}
.hsw-graph-pill:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-graph-pill:disabled{opacity:.38;cursor:default}
.hsw-zoom-group{display:inline-flex;align-items:center;gap:2px}
.hsw-zoom-btn{min-width:22px;padding:0 5px;font-weight:700}
.hsw-zoom-fit.is-on{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}

.hsw-graph-stage-wrap{position:relative;display:flex;flex-direction:column;min-height:0;flex:1}
.hsw-graph-stage{position:relative;display:flex;flex-direction:column;min-height:0;flex:1;align-items:center;justify-content:center;overflow:hidden}
.hsw-hive-svg,.hsw-mentions-svg{width:100%;height:100%;max-height:100%;display:block}
.hsw-hex{fill:color-mix(in srgb,var(--ui-bg-card) 82%,var(--ui-bg-elevated));stroke:var(--ui-stroke-secondary);stroke-width:1.75;stroke-linejoin:round;cursor:pointer;transition:stroke .15s ease,fill .15s ease}
.hsw-hex.is-center-hex{cursor:default;fill:color-mix(in srgb,var(--ui-bg-secondary) 90%,var(--ui-bg-elevated))}
.hsw-hex.is-done{stroke:color-mix(in srgb,var(--ui-green) 78%,transparent)}
.hsw-hex.is-active{stroke:color-mix(in srgb,var(--ui-accent) 75%,transparent)}
.hsw-hex.is-wait{stroke:color-mix(in srgb,var(--ui-yellow,#d9a441) 82%,transparent)}
.hsw-hex.is-cancelled{stroke:color-mix(in srgb,var(--ui-yellow,#d9a441) 68%,var(--ui-stroke-secondary))}
.hsw-hex.is-muted{stroke:var(--ui-stroke-secondary)}
.hsw-hex.is-sent{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2.3}
.hsw-hex.is-selected{fill:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--ui-bg-elevated));stroke-width:2.4}
.hsw-hex-pulse-ring{fill:none;stroke:var(--ui-blue,var(--ui-accent));stroke-linejoin:round;pointer-events:none;animation:hsw-ring-pulse .95s ease-out forwards}
@keyframes hsw-ring-pulse{0%{opacity:.85;stroke-width:2.2}100%{opacity:0;stroke-width:7}}
@keyframes hsw-flow-dash{to{stroke-dashoffset:-22}}
.hsw-hex-link{stroke:var(--ui-stroke-tertiary);stroke-width:1;opacity:.45}
.hsw-hex-link.is-pulse{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2;opacity:.95;stroke-dasharray:6 5;animation:hsw-flow-dash .9s linear infinite}
.hsw-hex-link.is-wait{stroke:var(--ui-yellow,#d9a441);stroke-dasharray:4 3;opacity:.75}
.hsw-hex-fo{overflow:visible}

.hsw-hive-compact{justify-content:flex-start;align-items:stretch;gap:7px;overflow-y:auto;overscroll-behavior:contain;padding:22px 1px 4px}
.hsw-hive-hero{display:flex;align-items:center;gap:8px;width:100%;padding:6px 10px;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:var(--ui-bg-secondary);color:var(--ui-text-primary);text-align:start;cursor:pointer;flex:none}
.hsw-hive-hero:hover:not(:disabled){background:var(--ui-row-hover-background)}
.hsw-hive-hero:disabled{cursor:default}
.hsw-hive-hero.is-done{border-color:color-mix(in srgb,var(--ui-green) 55%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-active{border-color:color-mix(in srgb,var(--ui-accent) 55%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 60%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-cancelled{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,var(--ui-stroke-secondary))}
.hsw-hive-hero.is-sent{border-color:var(--ui-blue,var(--ui-accent));box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 35%,transparent)}
.hsw-hive-hero-info{display:flex;flex-direction:column;gap:1px;min-width:0;flex:1}
.hsw-hive-hero-name{font-size:.76rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-hive-hero-sub{font-size:.66rem;color:var(--ui-text-tertiary)}
.hsw-hive-compact-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;width:100%;overflow:visible}
.hsw-hive-cell{display:flex;flex-direction:column;gap:5px;padding:7px 8px;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-card) 85%,var(--ui-bg-elevated));min-width:0;overflow:visible}
.hsw-hive-cell.is-done{border-color:color-mix(in srgb,var(--ui-green) 55%,transparent)}
.hsw-hive-cell.is-active{border-color:color-mix(in srgb,var(--ui-accent) 55%,transparent)}
.hsw-hive-cell.is-wait{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 65%,transparent)}
.hsw-hive-cell.is-cancelled{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 58%,transparent)}
.hsw-hive-cell.is-sent{border-color:var(--ui-blue,var(--ui-accent))}
.hsw-hive-cell.is-selected{background:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--ui-bg-elevated));border-width:1.5px}
.hsw-hive-cell.is-dimmed{opacity:.42}
.hsw-hive-cell-head{display:flex;align-items:flex-start;justify-content:space-between;gap:5px;border:0;background:transparent;padding:0;color:inherit;text-align:start;cursor:pointer;width:100%}
.hsw-hive-cell-title{font-size:10.5px;line-height:1.22;font-weight:650;color:var(--ui-text-primary);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.hsw-hive-cell-count{font-size:10px;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-tertiary);flex:none}
.hsw-hive-cell-members{display:flex;flex-wrap:wrap;gap:4px}
.hsw-hive-cell-member{display:inline-flex;align-items:center;gap:4px;max-width:100%;padding-block:2px;padding-inline:3px 6px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--hsw-sink-2);color:var(--ui-text-secondary);font-size:10px;cursor:pointer}
.hsw-hive-cell-member:hover:not(:disabled){background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary)}
.hsw-hive-cell-member:disabled{cursor:default}
.hsw-hive-cell-member.is-retired{opacity:.45}
.hsw-hive-cell-member.is-queued{opacity:.32}
.hsw-hive-cell-member.is-working{border-color:color-mix(in srgb,var(--ui-green) 42%,transparent);color:var(--ui-text-primary)}
.hsw-hive-cell-member.is-hot{border-color:var(--ui-blue,var(--ui-accent));background:color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 16%,transparent)}
.hsw-hive-cell-mname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:86px;font-size:10px}

.hsw-mentions-compact{justify-content:space-between;align-items:stretch}
.hsw-mflow-scroll{display:flex;flex-direction:column;gap:5px;min-height:0;flex:1;overflow-y:auto;overscroll-behavior:contain;padding:2px 1px}
.hsw-mflow-tier{display:flex;flex-direction:column;align-items:center;gap:3px}
.hsw-mflow-tier-lbl{font-size:.58rem;text-transform:uppercase;letter-spacing:.05em;color:var(--ui-text-quaternary)}
.hsw-mflow-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:5px}
.hsw-mflow-arrow{text-align:center;font-size:.72rem;line-height:1;color:var(--ui-text-quaternary)}
.hsw-mflow-lanes{display:flex;flex-direction:column;gap:6px}
.hsw-mflow-lane{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:9px;background:var(--hsw-sink-1)}
.hsw-mflow-lane.is-selected{border-color:var(--ui-accent);background:var(--ui-bg-secondary)}
.hsw-mflow-lane-head{border:0;background:transparent;padding:0;text-align:start;font-size:.68rem;font-weight:650;color:var(--ui-text-secondary);cursor:pointer}
.hsw-mflow-lane-head:hover{color:var(--ui-text-primary)}
.hsw-mflow-lane-nodes{display:flex;flex-wrap:wrap;gap:5px}
.hsw-mflow-pill{width:auto;height:auto;min-height:30px;padding-block:2px;padding-inline:5px 8px;font-size:10px}
.hsw-mflow-cnt{font-size:.6rem}

.hsw-graph-inspector{position:absolute;inset-inline-start:8px;bottom:8px;z-index:20;pointer-events:none;display:flex;flex-direction:column;gap:3px;max-width:calc(100% - 16px);padding:6px 9px;border:1px solid var(--ui-stroke-secondary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-elevated) 94%,var(--hsw-chip-bg-mix));box-shadow:0 8px 22px rgba(0,0,0,.48)}
.hsw-graph-inspector.is-above-callout{bottom:38px}
.hsw-inspector-head{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:.68rem}
.hsw-inspector-name{font-weight:650;color:var(--ui-text-primary)}
.hsw-inspector-state{padding:0 5px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);font-size:.6rem;color:var(--ui-text-tertiary)}
.hsw-inspector-state.is-working{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 38%,transparent)}
.hsw-inspector-state.is-wait{color:var(--hsw-warn-fg);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 40%,transparent)}
.hsw-inspector-meta{font-size:.64rem;color:var(--ui-text-tertiary)}

.hsw-hex-inner{display:flex;flex-direction:column;align-items:center;justify-content:space-between;width:100%;height:100%;padding:4px 2px;box-sizing:border-box}
.hsw-hex-head{display:flex;flex-direction:column;align-items:center;gap:1px;border:0;background:transparent;padding:0;cursor:pointer;width:100%;color:inherit}
.hsw-hex-title{font-size:10px;line-height:1.18;font-weight:600;color:var(--ui-text-primary);text-align:center;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;max-width:126px}
.hsw-hex-count{font-size:9px;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-tertiary)}
.hsw-hex-members{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:4px 5px;width:100%;margin:auto 0}
.hsw-hex-member{display:flex;flex-direction:column;align-items:center;gap:2px;width:48px;padding:2px 1px;border:0;border-radius:6px;background:transparent;cursor:pointer;color:var(--ui-text-secondary)}
.hsw-hex-member:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-hex-member:disabled{cursor:default}
.hsw-hex-member.is-retired{opacity:.42}
.hsw-hex-member.is-queued{opacity:.28}
.hsw-hex-member.is-working .hsw-hex-mname{color:var(--ui-text-primary);font-weight:600}
.hsw-hex-member.is-hot{background:color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 18%,transparent);box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 60%,transparent)}
.hsw-hex-av-wrap{position:relative;display:inline-flex}
.hsw-hex-dot{position:absolute;top:-2px;inset-inline-end:-3px;width:6px;height:6px;border-radius:50%;border:1px solid var(--ui-bg-elevated);background:var(--ui-text-quaternary);box-sizing:border-box}
.hsw-hex-dot.is-working{background:var(--ui-green);animation:hsw-pulse 2s ease-in-out infinite}
.hsw-hex-dot.is-parked{border-width:1.5px;border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,var(--ui-text-quaternary));background:var(--ui-bg-elevated)}
.hsw-hex-dot.is-wait{background:var(--ui-yellow,#d9a441)}
.hsw-hex-dot.is-retired{background:var(--ui-text-quaternary)}
.hsw-hex-wake{position:absolute;bottom:-3px;inset-inline-end:-5px;padding:0 3px;border-radius:999px;background:var(--ui-bg-tertiary);border:1px solid var(--ui-stroke-tertiary);font-size:7px;line-height:1.25;font-family:var(--dt-font-mono,monospace);color:var(--ui-text-secondary)}
.hsw-hex-mname{font-size:8.2px;line-height:1.1;max-width:46px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary)}
.hsw-hex-more{padding:1px 5px;border-radius:999px;background:var(--ui-bg-tertiary);font-size:8.5px;color:var(--ui-text-tertiary)}

.hsw-hex-center-btn{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;width:100%;height:100%;border:0;background:transparent;color:var(--ui-text-primary);cursor:pointer;padding:4px}
.hsw-hex-center-btn:disabled{cursor:default}
.hsw-hex-center-name{font-size:11.5px;font-weight:650;color:var(--ui-text-primary)}
.hsw-hex-center-sub{font-size:9.5px;color:var(--ui-text-tertiary)}

.hsw-mentions-ring{fill:none;stroke:var(--ui-stroke-tertiary);stroke-dasharray:3 5;opacity:.45}
.hsw-edge{fill:none;stroke:var(--ui-text-quaternary);stroke-width:1.3;opacity:.42;transition:opacity .15s ease,stroke-width .15s ease}
.hsw-edge.is-pass{stroke:var(--ui-green);opacity:.72}
.hsw-edge.is-wait{stroke:var(--ui-yellow,#d9a441);stroke-dasharray:4 3;opacity:.82}
.hsw-edge.is-hot{stroke:var(--ui-blue,var(--ui-accent));stroke-width:2.5;opacity:1;stroke-dasharray:6 5;animation:hsw-flow-dash .9s linear infinite}
.hsw-edge.is-dimmed{opacity:.12}
.hsw-dep-edge{fill:none;stroke:color-mix(in srgb,var(--ui-text-tertiary) 38%,transparent);stroke-width:1.15;stroke-dasharray:4 3;transition:opacity .16s ease}
.hsw-dep-edge.is-dimmed{opacity:.14}
.hsw-hex-dep-link{stroke:color-mix(in srgb,var(--ui-text-tertiary) 30%,transparent);stroke-width:1.1;stroke-dasharray:4 3}
.hsw-arr.is-info{fill:var(--ui-text-quaternary)}
.hsw-arr.is-pass{fill:var(--ui-green)}
.hsw-arr.is-wait{fill:var(--ui-yellow,#d9a441)}
.hsw-arr.is-hot{fill:var(--ui-blue,var(--ui-accent))}
.hsw-arr.is-dep{fill:color-mix(in srgb,var(--ui-text-tertiary) 58%,transparent)}
.hsw-hex-members.is-dense{gap:2px 3px}
.hsw-hex-members.is-dense .hsw-hex-member{width:40px;padding:1px}
.hsw-hex-members.is-dense .hsw-hex-mname{max-width:38px;font-size:7.6px}
.hsw-mnode.is-dense{padding:0 5px;font-size:8.4px}

.hsw-mnode{display:flex;align-items:center;justify-content:center;gap:5px;width:100%;height:100%;padding:0 7px;border:1px solid var(--ui-stroke-secondary);border-radius:999px;background:var(--ui-bg-secondary);color:var(--ui-text-primary);font-size:9.5px;font-weight:550;cursor:pointer;box-sizing:border-box}
.hsw-mnode:hover:not(:disabled){background:var(--ui-row-hover-background);border-color:var(--ui-stroke-primary)}
.hsw-mnode.is-center{border-color:color-mix(in srgb,var(--ui-green) 50%,var(--ui-stroke-secondary));background:var(--ui-bg-elevated);font-weight:650}
.hsw-mnode.is-authority{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 52%,var(--ui-stroke-secondary));background:var(--ui-bg-elevated);font-weight:650}
.hsw-mnode.is-working{border-color:color-mix(in srgb,var(--ui-green) 42%,var(--ui-stroke-secondary))}
.hsw-mnode.is-retired{opacity:.42}
.hsw-mnode.is-queued{opacity:.28}
.hsw-mnode.is-hot{border-color:var(--ui-blue,var(--ui-accent));box-shadow:0 0 0 1px color-mix(in srgb,var(--ui-blue,var(--ui-accent)) 45%,transparent)}
.hsw-mnode-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-edge-badge{pointer-events:none}
.hsw-edge-badge-bg{fill:var(--ui-bg-elevated);stroke:var(--ui-stroke-secondary);stroke-width:1}
.hsw-edge-badge.is-hot .hsw-edge-badge-bg{stroke:var(--ui-blue,var(--ui-accent))}
.hsw-edge-badge-txt{fill:var(--ui-text-secondary);font-size:8px;font-family:var(--dt-font-mono,monospace);font-weight:600}

.hsw-event-callout{display:flex;align-items:center;gap:7px;width:100%;height:26px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.66rem;text-align:start;cursor:pointer;flex:none;margin-top:4px}
.hsw-event-callout:hover{background:var(--ui-row-hover-background);border-color:var(--ui-stroke-secondary)}
.hsw-event-callout.is-empty{cursor:default;color:var(--ui-text-quaternary)}
.hsw-callout-seq{color:var(--ui-text-tertiary);flex:none}
.hsw-callout-route{font-weight:600;color:var(--ui-text-primary);white-space:nowrap;flex:none}
.hsw-callout-kind{padding:1px 5px;border-radius:4px;background:var(--ui-bg-quaternary);font-size:.58rem;text-transform:uppercase;flex:none}
.hsw-callout-kind.is-pass{color:var(--ui-green)}
.hsw-callout-kind.is-wait{color:var(--hsw-warn-fg)}
.hsw-callout-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);min-width:0}

.hsw-hex-group.is-dimmed{opacity:.38}
.hsw-mnode.is-dimmed{opacity:.3}
.hsw-graph-cluster-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:5px 9px;border:1px solid color-mix(in srgb,var(--ui-accent) 40%,var(--ui-stroke-tertiary));border-radius:8px;background:var(--ui-bg-secondary);flex:none}
.hsw-cluster-bar-title{font-size:.71rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-cluster-bar-members{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-cluster-bar-btn{margin-inline-start:auto;border:0;background:transparent;color:var(--ui-accent);font-size:.67rem;font-weight:600;cursor:pointer;padding:0}
.hsw-cluster-bar-btn:hover{text-decoration:underline}
.hsw-cluster-bar-close{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;border:0;border-radius:4px;background:transparent;color:var(--ui-text-tertiary);font-size:.66rem;cursor:pointer}
.hsw-cluster-bar-close:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

.hsw-graph-legend{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding:2px 2px 0;font-size:.64rem;color:var(--ui-text-tertiary);flex:none}
.hsw-leg-item{display:inline-flex;align-items:center;gap:5px}
.hsw-leg-line{display:inline-block;width:14px;height:2px;border-radius:1px}
.hsw-leg-line.is-done{background:var(--ui-green)}
.hsw-leg-line.is-sent{background:var(--ui-blue,var(--ui-accent))}
.hsw-leg-dash{display:inline-block;width:14px;height:0;border-top:2px dashed var(--ui-yellow,#d9a441)}

.hsw-foot{display:flex;align-items:center;flex-wrap:wrap;gap:4px 6px;min-height:24px;padding:4px 14px;border-radius:0 0 11px 11px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.64rem;color:var(--ui-text-tertiary);background:var(--hsw-sink-1);overflow:visible}
.hsw-foot-right{margin-inline-start:auto}
.hsw-stat-wrap,.hsw-absorb{position:relative;display:inline-flex;align-items:center;font-variant-numeric:tabular-nums;border-radius:4px;padding:0 2px;z-index:2;overflow:visible}
.hsw-pill.hsw-absorb{padding:0 .35rem;border-radius:999px}
.hsw-chip.hsw-absorb{padding:1px 6px;border-radius:4px}
.hsw-hex-wake.hsw-absorb{position:absolute;bottom:-3px;inset-inline-end:-5px;padding:0 3px;border-radius:999px}
.hsw-stat-wrap.is-zero{opacity:.65}
.hsw-absorb.is-impact-a,.hsw-absorb.is-impact-b{z-index:12}
.hsw-stat-val,.hsw-absorb-val{display:inline-block;transform-origin:center center;border-radius:4px;padding:0 3px;margin:0 -3px;transition:color .18s ease,text-shadow .18s ease}
.hsw-absorb.is-impact-a .hsw-absorb-val,.hsw-absorb.is-impact-b .hsw-absorb-val{will-change:transform}
.hsw-absorb.is-impact-a .hsw-absorb-val{animation:hsw-impact-pop-a .24s ease-out both}
.hsw-absorb.is-impact-b .hsw-absorb-val{animation:hsw-impact-pop-b .24s ease-out both}
.hsw-absorb.is-imp-tokens .hsw-absorb-val{color:var(--hsw-warn-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-warn-fg) 45%,transparent)}
.hsw-absorb.is-imp-tools .hsw-absorb-val{color:var(--hsw-info-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-info-fg) 48%,transparent)}
.hsw-absorb.is-imp-posts .hsw-absorb-val{color:var(--hsw-violet-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-violet-fg) 45%,transparent)}
.hsw-absorb.is-imp-activated .hsw-absorb-val{color:var(--hsw-good-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-good-fg) 48%,transparent)}
.hsw-absorb.is-imp-standby .hsw-absorb-val{color:var(--hsw-blue-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-blue-fg) 40%,transparent)}
.hsw-absorb.is-imp-retiring .hsw-absorb-val{color:var(--hsw-rose-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-rose-fg) 42%,transparent)}
.hsw-absorb.is-imp-attention .hsw-absorb-val{color:var(--hsw-bad-fg);text-shadow:0 0 8px color-mix(in srgb,var(--hsw-bad-fg) 50%,transparent)}
.hsw-absorb.is-imp-good .hsw-absorb-val{color:var(--ui-green,rgb(31,138,101));text-shadow:0 0 10px color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 55%,transparent)}
.hsw-absorb.is-imp-cyan .hsw-absorb-val{color:var(--ui-cyan,rgb(76,127,140));text-shadow:0 0 10px color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 60%,transparent)}
.hsw-absorb.is-imp-info .hsw-absorb-val{color:var(--ui-accent);text-shadow:0 0 10px color-mix(in srgb,var(--ui-accent) 55%,transparent)}
.hsw-absorb.is-imp-warn .hsw-absorb-val{color:var(--hsw-warn-fg);text-shadow:0 0 10px color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent)}
.hsw-absorb.is-imp-bad .hsw-absorb-val{color:var(--ui-red,rgb(207,45,86));text-shadow:0 0 10px color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 55%,transparent)}
.hsw-stat-delta,.hsw-absorb-chip{position:absolute;left:50%;top:0;pointer-events:none;z-index:30;padding:1px 6px;border-radius:999px;font-size:.63rem;font-weight:750;line-height:1.35;white-space:nowrap;border:1px solid transparent;box-shadow:0 3px 10px rgba(0,0,0,.45);will-change:transform,opacity;--hsw-spawn-y:-26px;animation:hsw-absorb-dive .68s ease-out both}
.hsw-absorb-chip.is-fx-overlay{position:fixed;left:0;top:0;z-index:2147483001;font-size:10px;font-weight:750;line-height:1.18;letter-spacing:.015em;font-variant-numeric:tabular-nums;padding:1px 6px;border-radius:999px;border:1px solid transparent;background:color-mix(in srgb,var(--hsw-chip-bg-mix) 88%,transparent);backdrop-filter:blur(6px) saturate(1.35);-webkit-backdrop-filter:blur(6px) saturate(1.35);box-shadow:inset 0 .5px 0 rgba(255,255,255,.16),0 2px 8px rgba(0,0,0,.28);animation:none!important}
.hsw-fx-ring{position:fixed;left:0;top:0;border-radius:999px;border:1px solid transparent;background:transparent;pointer-events:none;z-index:2147483000;will-change:transform,opacity}
.hsw-foot-now-wrap{display:inline-flex;align-items:center;gap:4px}
.hsw-absorb.is-place-compact .hsw-absorb-chip{--hsw-spawn-y:-20px;font-size:.59rem}
.hsw-absorb.is-place-below .hsw-absorb-chip{--hsw-spawn-y:20px}
.hsw-absorb-chip.is-tone-tokens{color:var(--hsw-warn-fg);background:color-mix(in srgb,var(--hsw-warn-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-warn-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-tools{color:var(--hsw-info-fg);background:color-mix(in srgb,var(--hsw-info-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-info-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-posts{color:var(--hsw-violet-fg);background:color-mix(in srgb,var(--hsw-violet-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-violet-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-activated{color:var(--hsw-good-fg);background:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-standby{color:var(--hsw-blue-fg);background:color-mix(in srgb,var(--hsw-blue-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-blue-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-retiring{color:var(--hsw-rose-fg);background:color-mix(in srgb,var(--hsw-rose-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-rose-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-attention{color:var(--hsw-bad-fg);background:color-mix(in srgb,var(--hsw-bad-fg) var(--hsw-tone-bg-mix),var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--hsw-bad-fg) var(--hsw-tone-bd-mix),transparent)}
.hsw-absorb-chip.is-tone-good{color:var(--ui-green,rgb(31,138,101));background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 18%,var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 48%,transparent)}
.hsw-absorb-chip.is-tone-cyan{color:var(--ui-cyan,rgb(76,127,140));background:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 20%,var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--ui-cyan,rgb(76,127,140)) 50%,transparent)}
.hsw-absorb-chip.is-tone-info{color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 18%,var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--ui-accent) 48%,transparent)}
.hsw-absorb-chip.is-tone-warn{color:var(--hsw-warn-fg);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 18%,var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 48%,transparent)}
.hsw-absorb-chip.is-tone-bad{color:var(--ui-red,rgb(207,45,86));background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 18%,var(--hsw-chip-bg-mix));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 48%,transparent)}
@keyframes hsw-absorb-dive{0%{opacity:0;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),calc(var(--hsw-spawn-y) * .35),0) scale(.65);animation-timing-function:ease-out}22%{opacity:1;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),var(--hsw-spawn-y),0) scale(1.18);animation-timing-function:ease-in-out}34%{opacity:1;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),calc(var(--hsw-spawn-y) + 2px),0) scale(1.12);animation-timing-function:ease-in-out}46%{opacity:1;transform:translate3d(calc(-50% + var(--hsw-dx,0px)),var(--hsw-spawn-y),0) scale(1.16);animation-timing-function:cubic-bezier(.55,.04,.85,.45)}74%{opacity:.95;transform:translate3d(-50%,-1px,0) scale(.42);animation-timing-function:ease-out}100%{opacity:0;transform:translate3d(-50%,2px,0) scale(.28)}}
@keyframes hsw-impact-pop-a{0%{transform:scale(1)}28%{transform:scale(1.18)}64%{transform:scale(.96)}84%{transform:scale(1.03)}100%{transform:scale(1)}}
@keyframes hsw-impact-pop-b{0%{transform:scale(1)}28%{transform:scale(1.18)}64%{transform:scale(.96)}84%{transform:scale(1.03)}100%{transform:scale(1)}}
.hsw-foot-status.is-running{color:var(--ui-green,rgb(31,138,101))}
.hsw-foot-status.is-cancelled{color:var(--hsw-warn-fg)}

@starting-style{
  .hsw-board-card,.hsw-tool-card,.hsw-turn-prose,.hsw-turn-user{opacity:0}
  .hsw-handoff-chip{opacity:0;transform:translate3d(0,4px,0)}
}

@container hsw-root (max-width: 560px){
  .hsw-band-m-cache{display:none}
}

@container hsw-root (max-width: 480px){
  .hsw-band-m-posts{display:none}
}

@container hsw-root (max-width: 420px){
  .hsw-band{padding:0 6px;gap:6px}
  .hsw-band-transport{display:none}
  .hsw-band-title{white-space:nowrap;flex:none}
  .hsw-band-room{min-width:0;max-width:86px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:0 1 auto}
  .hsw-band-count{font-size:.66rem}
  .hsw-band-m-calls{display:none}
}

@container hsw-root (max-width: 340px){
  .hsw-band-room{max-width:56px}
  .hsw-band-tele{display:none}
}

@container hsw-card (max-width: 420px){
  .hsw-ws-top{flex-direction:column;flex-wrap:nowrap;row-gap:4px;column-gap:6px}
  .hsw-ws-title{flex:1 1 auto;min-width:120px}
  .hsw-ws-top>.hsw-spacer{display:none}
  .hsw-ws-tele{font-size:.64rem}
  .hsw-prog-wrap{margin-inline-start:auto;gap:6px}
  .hsw-ws-members,.hsw-ws-whisper,.hsw-ws-desc{padding-inline-start:0}
  .hsw-team-card{align-items:flex-start;gap:8px;padding:9px 10px}
  .hsw-team-top{flex-wrap:wrap;row-gap:3px}
  .hsw-team-top>.hsw-spacer{display:none}
  .hsw-member-card{gap:7px;padding:5px 7px}
  .hsw-member-card:not(.is-compact):not(.is-tile)>.hsw-avatar{width:76px!important;height:76px!important}
  .hsw-member-card.is-compact>.hsw-avatar,.hsw-member-card.is-tile>.hsw-avatar{width:56px!important;height:56px!important}
  .hsw-member-obj{display:none}
  .hsw-member-top>.hsw-spacer{display:none}
  .hsw-member-meta{flex:1 1 100%;flex-wrap:wrap;justify-content:flex-start}
}

@container hsw-card (max-width: 340px){
  .hsw-prog-track{width:34px}
}

.hsw-head-tool-btn{display:inline-flex;align-items:center;gap:4px}
.hsw-kbd{font-family:var(--dt-font-mono,monospace);font-size:.58rem;opacity:.75;padding:0 3px;border-radius:3px;border:1px solid var(--ui-stroke-tertiary)}
.hsw-bb-card{display:flex;flex-direction:column;gap:8px}
.hsw-bb-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.hsw-bb-tabs{align-self:flex-start;max-width:100%;overflow-x:auto}
.hsw-bb-sub{font-size:.67rem;color:var(--ui-text-tertiary);line-height:1.35;padding:0 2px}
.hsw-bb-title{font-size:.73rem;font-weight:600;color:var(--ui-text-primary);min-width:0;word-break:break-word}
.hsw-bb-list{display:flex;flex-direction:column;gap:6px;max-height:240px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none}
.hsw-bb-row{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--hsw-sink-1)}
.hsw-bb-row-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0}
.hsw-bb-text{font-size:.73rem;color:var(--ui-text-secondary);min-width:0;word-break:break-word}
.hsw-bb-empty{font-size:.72rem;padding:6px 2px}
.hsw-bb-board-pill{flex:none}
.hsw-files{display:flex;flex-direction:column;min-width:0;min-height:0;flex:1}
.hsw-files-scroll{display:flex;flex-direction:column;gap:10px;padding:4px 14px 12px;overflow-y:auto;overscroll-behavior:contain;overflow-anchor:none;min-height:0;flex:1}
.hsw-files-gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(132px,100%),1fr));gap:8px}
.hsw-file-thumb-card{display:flex;flex-direction:column;gap:5px;padding:6px}
.hsw-file-thumb-meta{display:flex;align-items:center;justify-content:space-between;gap:6px;min-width:0}
.hsw-file-thumb-name{font-size:.66rem;color:var(--ui-text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-files-list{display:flex;flex-direction:column;gap:6px}
.hsw-file-card{display:flex;flex-direction:column;gap:6px;padding:7px 9px}
.hsw-file-card-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0}
.hsw-annotations{display:flex;flex-direction:column;gap:4px;padding:6px 8px;margin-bottom:6px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:color-mix(in srgb,var(--ui-accent) 8%,transparent)}
.hsw-ann-row{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:.69rem;color:var(--ui-text-secondary)}
.hsw-timeline-stage{display:flex;flex-direction:column;gap:6px;padding:8px 10px;overflow-y:auto;overscroll-behavior:contain;align-items:stretch;justify-content:flex-start}
.hsw-tl-axis{display:flex;align-items:center;justify-content:space-between;font-size:.6rem;color:var(--ui-text-tertiary);padding:0 4px 2px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-tl-list{display:flex;flex-direction:column;gap:6px}
.hsw-tl-row{display:flex;align-items:center;gap:10px;min-width:0;padding:4px 6px;border-radius:7px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-1)}
.hsw-tl-row.is-dimmed{opacity:.36}
.hsw-tl-actor{display:flex;align-items:center;gap:7px;flex:0 0 132px;min-width:0;border:0;background:transparent;padding:0;text-align:start;cursor:pointer;color:var(--ui-text-primary)}
.hsw-tl-actor:disabled{cursor:default}
.hsw-tl-actor-meta{display:flex;flex-direction:column;min-width:0;gap:1px}
.hsw-tl-name{font-size:.69rem;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tl-role{font-size:.59rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tl-track{position:relative;flex:1;min-width:0;height:22px;border-radius:5px;background:var(--ui-bg-secondary);overflow:visible}
.hsw-tl-bar{position:absolute;top:4px;height:14px;border-radius:4px;display:inline-flex;align-items:center;padding:0 5px;box-sizing:border-box;font-size:.58rem;font-weight:600;color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 34%,var(--ui-bg-tertiary));border:1px solid color-mix(in srgb,var(--ui-accent) 52%,transparent);overflow:hidden;white-space:nowrap}
.hsw-tl-bar.is-working{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 34%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,transparent)}
.hsw-tl-bar.is-done{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 22%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 45%,transparent)}
.hsw-tl-bar.is-blocked{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 30%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 60%,transparent)}
.hsw-tl-bar.is-cancelled{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 20%,var(--ui-bg-tertiary));border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 52%,transparent);color:var(--ui-text-secondary)}
.hsw-tl-bar.is-waiting{background:var(--ui-bg-tertiary);border-color:var(--ui-stroke-tertiary);color:var(--ui-text-tertiary)}
.hsw-tl-bar.is-critical{box-shadow:0 0 0 1px var(--ui-accent),0 0 10px color-mix(in srgb,var(--ui-accent) 45%,transparent)}
.hsw-tl-bar.is-dimmed{opacity:.3}
.hsw-tl-bar-lbl{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-tl-dot{position:absolute;top:-3px;transform:translateX(-50%);z-index:3;padding:0 4px;height:14px;border-radius:999px;border:1px solid var(--ui-stroke-secondary);background:var(--ui-bg-elevated);color:var(--ui-text-secondary);font-size:.55rem;line-height:12px;cursor:pointer}
.hsw-tl-dot:hover{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-palette-backdrop{position:fixed;inset:0;z-index:9010;display:flex;align-items:flex-start;justify-content:center;padding:64px 10px 16px;background:rgba(0,0,0,.55);backdrop-filter:blur(4px)}
.hsw-palette-dialog{display:flex;flex-direction:column;width:100%;max-width:560px;max-height:min(420px,calc(100vh - 96px));border:1px solid var(--ui-stroke-primary);border-radius:11px;background:var(--ui-bg-elevated);box-shadow:0 18px 42px rgba(0,0,0,.62);overflow:hidden}
.hsw-palette-input-wrap{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--ui-stroke-tertiary)}
.hsw-palette-input-wrap:focus-within{border-bottom-color:var(--ui-accent);box-shadow:inset 0 -1px 0 var(--ui-accent)}
.hsw-palette-input{flex:1;min-width:0;border:0;outline:0;background:transparent;color:var(--ui-text-primary);font:inherit;font-size:.82rem}
.hsw-palette-list{display:flex;flex-direction:column;gap:2px;padding:6px;overflow-y:auto;overscroll-behavior:contain;max-height:300px}
.hsw-palette-item{display:flex;align-items:center;gap:8px;width:100%;padding:7px 9px;border:0;border-radius:7px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:.75rem;text-align:start;cursor:pointer}
.hsw-palette-item.is-active,.hsw-palette-item:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-palette-sec{font-size:.63rem;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary);min-width:64px;flex:none}
.hsw-palette-lbl{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:550}
.hsw-palette-meta{font-size:.66rem;color:var(--ui-text-tertiary);flex:none}
.hsw-palette-empty{padding:18px 12px;text-align:center;font-size:.75rem}
.hsw-palette-foot{padding:6px 12px;border-top:1px solid var(--ui-stroke-tertiary);font-size:.63rem}

@container hsw-panel (max-width: 559px){
  .hsw-tl-row{flex-direction:column;align-items:stretch;gap:5px}
  .hsw-tl-actor{flex:none;width:100%}
  .hsw-files-scroll{padding:4px 10px 10px}
}

@container hsw-panel (max-width: 540px){
  .hsw-head{padding-block:6px 2px;padding-inline:10px 8px;gap:6px}
  .hsw-transport-pill{display:none}
  .hsw-version-banner{margin-inline:10px}
  .hsw-cap-strip{padding-inline:10px;gap:2px 8px}
  .hsw-tabs{gap:10px;padding:0 10px}
  .hsw-breadcrumbs{padding:3px 10px}
  .hsw-rows{padding:22px 10px 10px;gap:8px}
  .hsw-toolbar{padding:8px 10px 6px}
  .hsw-ws-filter-bar{padding:4px 10px 6px}
  .hsw-feed-body{padding:8px 10px 10px}
  .hsw-needs-you{flex-wrap:wrap;gap:8px;padding:8px 10px}
  .hsw-needs-you .hsw-link-btn{margin-inline-start:auto}
  .hsw-ws-members,.hsw-ws-whisper,.hsw-ws-desc{padding-inline-start:0}
  .hsw-handoff-txt{max-width:200px}
  .hsw-board-card{gap:8px;padding:7px 8px}
  .hsw-graph{padding:6px 8px 6px}
  .hsw-graph-bar{gap:6px}
  .hsw-event-callout{height:auto;min-height:26px;padding:4px 8px}
  .hsw-callout-text{white-space:normal;display:-webkit-box;-webkit-line-clamp:1;-webkit-box-orient:vertical}
  .hsw-foot{padding:5px 10px;gap:4px 6px;min-height:24px}
  .hsw-foot-right{margin-inline-start:0}
}

@container hsw-panel (max-width: 380px){
  .hsw-head-title{font-size:.78rem}
  .hsw-live-label{display:none}
  .hsw-cap-profile-k{display:none}
  .hsw-tabs{gap:8px}
  .hsw-tab{font-size:.72rem}
  .hsw-tab-n{display:none}
  .hsw-prog-track{width:36px}
  .hsw-foot-now-wrap,.hsw-foot-sep-now,.hsw-foot-updated{display:none}
}

@container hsw-panel (max-width: 460px){
  .hsw-graph-scrubber{flex-wrap:wrap;gap:5px 8px}
  .hsw-scrub-btns{order:0}
  .hsw-live-btn{order:1;margin-inline-start:auto}
  .hsw-scrubber-track{order:2;flex:1 1 100%;width:100%}
  .hsw-graph-bar{gap:5px 8px}
  .hsw-graph-controls{margin-inline-start:0;flex-wrap:wrap;width:100%;justify-content:space-between}
  .hsw-event-callout{flex-wrap:wrap;height:auto;min-height:26px;padding:5px 8px;gap:4px 6px}
  .hsw-callout-text{flex:1 1 100%;white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
  .hsw-graph-inspector.is-above-callout{bottom:48px}
}

@container hsw-panel (max-width: 340px){
  .hsw-head{gap:4px;padding-block:5px 2px;padding-inline:8px 6px}
  .hsw-live-badge{margin-inline-end:0;border-radius:999px;width:18px;padding:0;justify-content:center}
  .hsw-kbd{display:none}
  .hsw-tabs{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;scroll-snap-type:x proximity;gap:0 8px;padding:0 10px}
  .hsw-tabs::-webkit-scrollbar{display:none}
  .hsw-tab{height:26px;font-size:.7rem;white-space:nowrap;flex:none}
  .hsw-hive-compact-grid{grid-template-columns:minmax(0,1fr)}
}

@container hsw-drawer (max-width: 780px){
  .hsw-drawer-head{flex-wrap:wrap;align-items:flex-start;gap:6px 8px;padding:7px 10px}
  .hsw-drawer-head>.hsw-back-btn{order:0}
  .hsw-drawer-head>.hsw-avatar{order:1}
  .hsw-drawer-ident{order:2;flex:1 1 130px;min-width:0}
  .hsw-drawer-actions{order:3;margin-inline-start:auto}
  .hsw-drawer-head>.hsw-spacer{display:none}
  .hsw-drawer-meta{order:4;flex:1 1 100%;padding-inline-start:0;justify-content:flex-start}
}

@container hsw-drawer (max-width: 680px){
  .hsw-lane-bar{flex-wrap:wrap;padding:5px 10px;gap:6px}
  .hsw-say{flex-wrap:wrap;padding:6px 10px;gap:6px}
  .hsw-say-input{flex:1 1 180px}
}

@container hsw-drawer (max-width: 360px){
  .hsw-drawer-head>.hsw-avatar{width:44px!important;height:44px!important;min-width:44px!important}
  .hsw-drawer-ident{flex:1 1 80px}
  .hsw-drawer-meta{gap:6px}
  .hsw-lane-toggles{flex-wrap:wrap}
  .hsw-drawer-claims,.hsw-drawer-tasks,.hsw-drawer-artifacts{padding-inline:10px}
  .hsw-drawer-claims .hsw-lock-pill{max-width:100%}
}

@container hsw-panel (min-width: 820px){
  .hsw-ws-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;overflow:visible}
  .hsw-team-grid.is-cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;overflow:visible}
.hsw-team-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px;overflow:visible}
  .hsw-members-split{flex-direction:row;overflow:hidden}
  .hsw-members-split>.hsw-members-master{flex:0 0 clamp(290px,36%,380px);border-inline-end:1px solid var(--ui-stroke-tertiary);min-width:0;min-height:0;overflow:hidden}
  .hsw-members-split>.hsw-members-detail{display:flex;flex:1;min-width:0;min-height:0;overflow:hidden}
}

.hsw-chip.is-kind-note{color:var(--hsw-violet-fg);border-color:color-mix(in srgb,var(--hsw-violet-fg) var(--hsw-tone-bd-mix),transparent);background:color-mix(in srgb,var(--hsw-violet-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-file-preview-warn{font-size:.66rem;padding:4px 7px;border-radius:5px;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 38%,transparent);background:color-mix(in srgb,var(--hsw-warn-fg) 10%,transparent);color:var(--hsw-warn-fg)}
.hsw-attach-pre.is-note{max-height:320px;line-height:1.52;font-family:inherit;font-size:.73rem;color:var(--ui-text-primary)}

.hsw-mission-hud{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px 10px;padding:7px 11px;border-color:var(--ui-stroke-tertiary);background:linear-gradient(90deg,color-mix(in srgb,var(--ui-bg-secondary) 84%,var(--hsw-chip-bg-mix)) 0%,color-mix(in srgb,var(--ui-bg-tertiary) 66%,var(--hsw-chip-bg-mix)) 100%)}
.hsw-mission-hud.is-shipped{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 46%,var(--ui-stroke-tertiary));background:linear-gradient(90deg,color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 12%,var(--ui-bg-secondary)) 0%,color-mix(in srgb,var(--ui-bg-tertiary) 72%,var(--hsw-chip-bg-mix)) 100%)}
.hsw-mission-hud.is-cancelled{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 42%,var(--ui-stroke-tertiary))}
.hsw-mission-stepper{display:inline-flex;align-items:center;gap:4px;min-width:0;max-width:100%;flex-wrap:nowrap;overflow:hidden}
.hsw-mission-step{display:inline-flex;align-items:center;gap:4px;font-size:.64rem;font-weight:550;color:var(--ui-text-quaternary);white-space:nowrap;min-width:0}
.hsw-mission-step.is-done{color:var(--ui-text-secondary)}
.hsw-mission-step.is-current{color:var(--ui-text-primary);font-weight:650}
.hsw-mission-step.is-cancelled{color:var(--hsw-warn-fg);font-weight:650}
.hsw-mission-dot{display:inline-flex;align-items:center;justify-content:center;width:14px;height:14px;border-radius:999px;border:1px solid var(--ui-stroke-secondary);background:var(--hsw-sink-2);font-size:.54rem;font-weight:750;flex:none}
.hsw-mission-step.is-done .hsw-mission-dot{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 65%,transparent);background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 20%,transparent);color:var(--ui-green,rgb(31,138,101))}
.hsw-mission-step.is-current .hsw-mission-dot{border-color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 22%,transparent);box-shadow:0 0 0 2px color-mix(in srgb,var(--ui-accent) 22%,transparent)}
.hsw-mission-step.is-cancelled .hsw-mission-dot{border-color:var(--ui-yellow,#d9a441);color:var(--hsw-warn-fg);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 16%,transparent)}
.hsw-mission-conn{display:inline-block;width:12px;height:1px;background:var(--ui-stroke-tertiary);margin:0 1px;flex:none}
.hsw-mission-step.is-done .hsw-mission-conn{background:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 55%,transparent)}
.hsw-mission-meta{display:inline-flex;align-items:center;flex-wrap:wrap;gap:5px;min-width:0;max-width:100%}
.hsw-mission-stat{font-size:.63rem;color:var(--ui-text-tertiary);padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);white-space:nowrap}

.hsw-badge-row{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0;max-width:100%}
.hsw-badge-row.is-detailed{display:flex;flex-direction:column;align-items:stretch;gap:5px;width:100%}
.hsw-badge-chip{display:inline-flex;align-items:center;gap:3.5px;height:17px;padding:0 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2);font-size:.58rem;font-weight:600;line-height:1;color:var(--ui-text-secondary);white-space:nowrap;max-width:100%;overflow:hidden}
.hsw-badge-lbl{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-badge-ico{flex:none}
.hsw-badge-chip.is-tone-good,.hsw-badge-chip.is-tone-emerald,.hsw-badge-card.is-tone-good,.hsw-badge-card.is-tone-emerald{color:var(--hsw-good-fg);border-color:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bd-mix),transparent);background:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-badge-chip.is-tone-info,.hsw-badge-chip.is-tone-cyan,.hsw-badge-card.is-tone-info,.hsw-badge-card.is-tone-cyan{color:var(--hsw-info-fg);border-color:color-mix(in srgb,var(--hsw-info-fg) 38%,transparent);background:color-mix(in srgb,var(--hsw-info-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-badge-chip.is-tone-accent,.hsw-badge-chip.is-tone-violet,.hsw-badge-card.is-tone-accent,.hsw-badge-card.is-tone-violet{color:var(--hsw-violet-fg);border-color:color-mix(in srgb,var(--hsw-violet-fg) 38%,transparent);background:color-mix(in srgb,var(--hsw-violet-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-badge-chip.is-tone-warn,.hsw-badge-chip.is-tone-gold,.hsw-badge-card.is-tone-warn,.hsw-badge-card.is-tone-gold{color:var(--hsw-warn-fg);border-color:color-mix(in srgb,var(--hsw-warn-fg) 40%,transparent);background:color-mix(in srgb,var(--hsw-warn-fg) var(--hsw-tone-bg-mix),transparent)}
.hsw-badge-chip.is-tone-muted{color:var(--ui-text-tertiary);border-color:var(--ui-stroke-tertiary);background:var(--hsw-sink-2)}
.hsw-badge-card{display:flex;flex-direction:column;gap:2px;padding:5px 8px;border-radius:7px;border:1px solid var(--ui-stroke-tertiary);background:var(--hsw-sink-2)}
.hsw-badge-card-head{display:inline-flex;align-items:center;gap:5px;font-size:.67rem;font-weight:650}
.hsw-badge-card-proof{font-size:.63rem;color:var(--ui-text-secondary);line-height:1.35}

.hsw-av-bubble{display:inline-flex;align-items:center;gap:4px;max-width:min(220px,100%);min-width:0;height:18px;padding:0 7px;border-radius:999px;border:1px solid color-mix(in srgb,var(--ui-accent) 34%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--ui-accent) 10%,var(--hsw-sink-3));color:var(--ui-text-primary);font-size:.61rem;font-weight:550;line-height:1;overflow:hidden}
.hsw-av-bubble.is-st-writing,.hsw-av-bubble.is-st-running{border-color:color-mix(in srgb,var(--hsw-good-fg) 38%,transparent);background:color-mix(in srgb,var(--hsw-good-fg) 12%,transparent);color:var(--hsw-good-fg)}
.hsw-av-bubble.is-st-thinking,.hsw-av-bubble.is-st-reading,.hsw-av-bubble.is-st-searching{border-color:color-mix(in srgb,var(--hsw-info-fg) var(--hsw-tone-bd-mix),transparent);background:color-mix(in srgb,var(--hsw-info-fg) var(--hsw-tone-bg-mix),transparent);color:var(--hsw-info-fg)}
.hsw-av-bubble.is-st-coordinating,.hsw-av-bubble.is-st-reviewing{border-color:color-mix(in srgb,var(--hsw-violet-fg) 38%,transparent);background:color-mix(in srgb,var(--hsw-violet-fg) 12%,transparent);color:var(--hsw-violet-fg)}
.hsw-av-bubble.is-st-waiting_tool{border-color:color-mix(in srgb,var(--hsw-warn-fg) 36%,transparent);background:color-mix(in srgb,var(--hsw-warn-fg) 10%,transparent);color:var(--hsw-warn-fg)}
.hsw-av-bubble.is-st-done{border-color:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bd-mix),transparent);background:color-mix(in srgb,var(--hsw-good-fg) var(--hsw-tone-bg-mix),transparent);color:var(--hsw-good-fg)}
.hsw-av-bubble.is-st-blocked{border-color:color-mix(in srgb,var(--hsw-bad-fg) 48%,transparent);background:color-mix(in srgb,var(--hsw-bad-fg) 14%,transparent);color:var(--hsw-bad-fg)}
.hsw-av-bubble.is-st-standby{border-color:var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-text-tertiary) 14%,transparent);color:var(--ui-text-secondary)}
.hsw-av-bubble-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hsw-av-bubble-ico{flex:none;font-size:.6rem;font-weight:700}
.hsw-av-bubble-dots{display:inline-flex;align-items:center;gap:2px;flex:none}
.hsw-av-bubble-dots>span{width:3px;height:3px;border-radius:50%;background:currentColor;opacity:.4;animation:hsw-bubble-dot 1.2s ease-in-out infinite}
.hsw-av-bubble-dots>span:nth-child(2){animation-delay:.2s}
.hsw-av-bubble-dots>span:nth-child(3){animation-delay:.4s}
@keyframes hsw-bubble-dot{0%,100%{opacity:.3;transform:scale(.85)}50%{opacity:1;transform:scale(1.15)}}

.hsw-studio-backdrop{z-index:10010}
.hsw-studio-card{display:flex;flex-direction:column;width:min(94vw,820px);max-height:90vh;min-width:0;border:1px solid var(--ui-stroke-secondary);border-radius:12px;background:color-mix(in srgb,var(--ui-bg-elevated) 95%,var(--hsw-chip-bg-mix));overflow:hidden;box-shadow:0 20px 56px rgba(0,0,0,.72)}
.hsw-studio-name{font-size:.82rem;font-weight:700;color:var(--ui-text-primary);white-space:nowrap}
.hsw-studio-body{display:flex;flex-wrap:wrap;gap:14px;padding:14px;overflow-y:auto;overscroll-behavior:contain;align-items:flex-start}
.hsw-studio-stage{display:flex;flex-direction:column;align-items:center;gap:8px;flex:1 1 300px;min-width:0;max-width:100%}
.hsw-studio-frame{display:flex;align-items:center;justify-content:center;width:min(512px,56vh,84vw,100%);height:auto;max-width:100%;aspect-ratio:1/1;border-radius:14px;border:1px solid var(--ui-stroke-tertiary);background:radial-gradient(circle at 50% 42%,color-mix(in srgb,var(--ui-text-tertiary) 12%,transparent) 0%,var(--hsw-sink-3) 75%);padding:6px;box-sizing:border-box}
.hsw-studio-avatar{width:100%!important;height:100%!important;min-width:0!important;border-radius:10px}
.hsw-studio-bubble{max-width:min(360px,92%)}
.hsw-studio-sidebar{display:flex;flex-direction:column;gap:11px;flex:1 1 240px;min-width:0;max-width:100%}
.hsw-studio-sec{display:flex;flex-direction:column;gap:5px;min-width:0}
.hsw-studio-pills,.hsw-studio-meta-chips{display:flex;flex-wrap:wrap;gap:5px;min-width:0}
.hsw-fx-spark{display:none}

@container hsw-panel (max-width: 440px){
  .hsw-mission-step:not(.is-current) .hsw-mission-lbl{display:none}
  .hsw-mission-conn{width:8px}
}

.hsw-orphan-pill{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:999px;font-size:.66rem;font-weight:600;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 40%,transparent);background:color-mix(in srgb,var(--hsw-warn-fg) 12%,transparent);color:var(--hsw-warn-fg);white-space:nowrap}
.hsw-recover-btn{display:inline-flex;align-items:center;min-height:24px;padding:1px 6px;border-radius:999px;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 55%,transparent);background:color-mix(in srgb,var(--hsw-warn-fg) 20%,transparent);color:var(--hsw-warn-fg);font-size:.64rem;font-weight:600;cursor:pointer}
.hsw-recover-btn:hover{background:color-mix(in srgb,var(--hsw-warn-fg) 34%,transparent)}
@media (prefers-reduced-motion: reduce){ .hsw-prog-fill{transition:none} .hsw-band,.hsw-ws-card,.hsw-ws-chip,.hsw-team-card,.hsw-member-card,.hsw-tab,.hsw-stat-wrap,.hsw-absorb-val,.hsw-thinking-block,.hsw-board-card,.hsw-handoff-chip,.hsw-tool-card,.hsw-turn-prose,.hsw-turn-user,.hsw-standby-veil,.hsw-avatar.is-inspectable,.hsw-jump-latest{transition:none;transform:none} .hsw-dot-pulse,.hsw-hex-dot.is-working,.hsw-ws-chip-dot.is-working,.hsw-eq-bar,.hsw-stat-delta,.hsw-absorb-chip,.hsw-absorb.is-impact-a .hsw-absorb-val,.hsw-absorb.is-impact-b .hsw-absorb-val,.hsw-think-shimmer,.hsw-dither-dot,.hsw-hex-link.is-pulse,.hsw-edge.is-hot,.hsw-hex-pulse-ring,.hsw-av-bubble-dots>span{animation:none!important} }

/* RTL bidi-isolation: keep diffs, file paths, terminal commands, code, handles & SHA/seq chips crisp LTR */
.hsw-diff-wrap,.hsw-diff-block,.hsw-diff-split,.hsw-file-chip,.hsw-file-name,.hsw-file-thumb-name,.hsw-lock-pill>.hsw-mono,.hsw-tool-pre,.hsw-tool-preview,.hsw-attach-pre:not(.is-note),.hsw-md-code,.hsw-md-pre,.hsw-md-seq,.hsw-callout-seq,.hsw-wt-pill,.hsw-approval-tool,.hsw-audit-pill,.hsw-ws-chip,.hsw-member-name,.hsw-member-name-btn,.hsw-studio-name,.hsw-mention-badge,.hsw-cc-badge,.hsw-head-scope,.hsw-crumb-lbl,.hsw-mission-stat,.hsw-past-row-meta{direction:ltr;unicode-bidi:isolate}

/* ── Past swarms ──────────────────────────────────────────────────────────── */
.hsw-past-action{display:inline-flex;align-items:center;min-width:0}
.hsw-past-open{gap:5px}
.hsw-past-open-ico{font-size:.8rem;line-height:1;opacity:.85}
.hsw-past-overlay{position:fixed;inset:0;z-index:9020;display:flex;align-items:center;justify-content:center;padding:24px;background:rgba(0,0,0,.55);backdrop-filter:blur(2px)}
.hsw-past-drawer{display:flex;flex-direction:column;width:min(920px,94vw);height:min(760px,86vh);border:1px solid var(--ui-stroke-tertiary);border-radius:14px;background:var(--ui-bg-elevated);box-shadow:0 24px 64px rgba(0,0,0,.5);overflow:hidden}
.hsw-past-drawer-head{display:flex;align-items:center;gap:10px;padding:12px 14px;border-bottom:1px solid var(--ui-stroke-tertiary);min-width:0}
.hsw-past-drawer-title{font-size:.92rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-past-drawer-hint{flex:1 1 auto;min-width:0;font-size:.68rem;color:var(--ui-text-quaternary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-past{display:flex;flex-direction:column;gap:8px;flex:1 1 auto;min-height:0;overflow:hidden;padding:10px 12px 4px}
.hsw-past-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0}
.hsw-past-seg{display:inline-flex;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;overflow:hidden}
.hsw-past-seg-btn{appearance:none;border:0;background:transparent;color:var(--ui-text-tertiary);font-size:.71rem;padding:4px 10px;cursor:pointer}
.hsw-past-seg-btn.is-on{background:var(--ui-bg-elevated);color:var(--ui-text-primary);font-weight:600}
.hsw-past-search{flex:1 1 180px;min-width:120px}
.hsw-past-toggle{appearance:none;display:inline-flex;align-items:center;gap:4px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:transparent;color:var(--ui-text-tertiary);font-size:.69rem;padding:3px 9px;cursor:pointer;white-space:nowrap}
.hsw-past-toggle.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary);background:var(--ui-row-hover-background)}
.hsw-past-toggle:disabled{opacity:.55;cursor:default}
.hsw-past-list{display:flex;flex-direction:column;gap:6px;flex:1 1 auto;min-height:0;overflow-y:auto}
.hsw-past-row{display:flex;align-items:stretch;gap:6px;border:1px solid var(--ui-stroke-tertiary);border-radius:10px;background:var(--ui-bg-subtle,var(--hsw-frame-tint));padding:7px 8px;min-width:0}
.hsw-past-row.is-pruned{opacity:.72;border-style:dashed}
.hsw-past-row-pin{appearance:none;border:0;background:transparent;color:var(--ui-text-quaternary);font-size:.9rem;line-height:1;padding:2px 4px;cursor:pointer}
.hsw-past-row-pin.is-on{color:var(--ui-accent)}
.hsw-past-row-main{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;gap:2px;appearance:none;border:0;background:transparent;text-align:start;cursor:pointer;color:inherit;padding:0}
.hsw-past-row-goal{font-size:.79rem;font-weight:600;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-past-row-meta{font-size:.66rem;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-past-row-open{appearance:none;border:0;background:transparent;color:var(--ui-text-tertiary);font-size:.69rem;cursor:pointer;white-space:nowrap;padding:0 4px}
.hsw-past-row-open:hover,.hsw-past-row-main:hover .hsw-past-row-goal{color:var(--ui-text-primary)}
.hsw-past-foot{font-size:.66rem;color:var(--ui-text-quaternary);padding:2px 2px 6px}
.hsw-past-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;padding:28px 16px;text-align:center;color:var(--ui-text-tertiary);font-size:.76rem;flex:1 1 auto}
.hsw-past-empty.is-error{color:var(--ui-text-secondary)}
.hsw-past-retry{appearance:none;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:transparent;color:var(--ui-text-primary);font-size:.71rem;padding:3px 10px;cursor:pointer}
.hsw-past-detail{display:flex;flex-direction:column;gap:9px;flex:1 1 auto;min-height:0;overflow-y:auto;padding:2px 2px 8px}
.hsw-past-detail-head{display:flex;align-items:center;gap:8px;min-width:0}
.hsw-past-back{appearance:none;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:transparent;color:var(--ui-text-tertiary);font-size:.7rem;padding:2px 7px;cursor:pointer;white-space:nowrap}
.hsw-past-detail-goal{flex:1 1 auto;min-width:0;font-size:.84rem;font-weight:650;color:var(--ui-text-primary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-past-pin{appearance:none;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:transparent;color:var(--ui-text-tertiary);font-size:.68rem;padding:2px 9px;cursor:pointer;white-space:nowrap}
.hsw-past-pin.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-past-pin:disabled{opacity:.55;cursor:default}
.hsw-past-meta{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;font-size:.69rem;color:var(--ui-text-tertiary);min-width:0}
.hsw-past-tombstone{border:1px dashed color-mix(in srgb,var(--hsw-warn-fg) 50%,transparent);border-radius:8px;background:color-mix(in srgb,var(--hsw-warn-fg) 8%,transparent);color:var(--hsw-warn-fg);font-size:.7rem;padding:6px 8px}
.hsw-past-block{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-past-block-title{font-size:.66rem;font-weight:650;letter-spacing:.04em;text-transform:uppercase;color:var(--ui-text-quaternary)}
.hsw-past-summary{font-size:.75rem;color:var(--ui-text-secondary);line-height:1.45;white-space:pre-wrap;overflow-wrap:anywhere}
.hsw-past-chips{display:flex;flex-wrap:wrap;gap:5px}
.hsw-past-chip{border:1px solid var(--ui-stroke-tertiary);border-radius:999px;font-size:.65rem;padding:1px 7px;color:var(--ui-text-tertiary)}
.hsw-past-rows{display:flex;flex-direction:column;gap:3px;min-height:0}
.hsw-past-verdict,.hsw-past-artifact{display:flex;align-items:baseline;gap:8px;font-size:.71rem;color:var(--ui-text-secondary);min-width:0}
.hsw-past-verdict-word{font-weight:600;color:var(--ui-text-primary)}
.hsw-past-artifact-name{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;direction:ltr;unicode-bidi:isolate}
.hsw-past-git{font-size:.72rem;color:var(--ui-text-secondary);direction:ltr;unicode-bidi:isolate}
.hsw-past-actions{display:flex;align-items:center;gap:9px;flex-wrap:wrap;border-top:1px solid var(--ui-stroke-tertiary);padding-top:8px;margin-top:2px}
.hsw-past-fork{appearance:none;border:1px solid var(--ui-accent);border-radius:8px;background:var(--ui-row-hover-background);color:var(--ui-text-primary);font-size:.73rem;font-weight:600;padding:4px 11px;cursor:pointer}
.hsw-past-fork:disabled{opacity:.6;cursor:default}
.hsw-past-note{font-size:.69rem;color:var(--ui-text-tertiary);min-width:0;overflow-wrap:anywhere}
.hsw-paused-scope{display:flex;flex-direction:column;gap:8px;padding:11px 13px;border:1px solid color-mix(in srgb,var(--ui-yellow,var(--ui-accent)) 48%,transparent);border-radius:10px;background:color-mix(in srgb,var(--ui-yellow,var(--ui-accent)) 9%,transparent)}
.hsw-paused-head{display:flex;align-items:center;gap:8px;min-width:0;font-size:.76rem}
.hsw-paused-actions{display:inline-flex;align-items:center;flex-wrap:wrap;gap:6px}
.hsw-rev-strip{display:inline-flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}
.hsw-rev-action{display:inline-flex;align-items:center;gap:5px;min-width:0}
.hsw-rev-note{font-size:.66rem;max-width:24ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-head-btn.is-danger:hover:not(:disabled){border-color:color-mix(in srgb,var(--hsw-bad-fg) 62%,transparent);color:var(--hsw-bad-fg)}
@container hsw-panel (max-width: 520px){
  .hsw-past-search{flex-basis:100%}
  .hsw-past-row-open{display:none}
  .hsw-paused-head{flex-wrap:wrap}
}
/* ── Section error cards: a malformed payload degrades one region, never the cockpit ── */
.hsw-error-card{display:flex;flex-direction:column;gap:8px;min-width:0;padding:12px;border:1px solid color-mix(in srgb,var(--ui-red) 45%,var(--ui-stroke-tertiary));border-radius:10px;background:color-mix(in srgb,var(--ui-red) 8%,var(--ui-bg-elevated));color:var(--ui-text-secondary);font-size:.78rem}
.hsw-error-card-head{display:flex;align-items:center;gap:8px;min-width:0;color:var(--ui-red)}
.hsw-error-card-title{font-weight:600;color:var(--ui-text-primary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-error-card-detail{min-width:0;overflow-wrap:anywhere;color:var(--ui-text-tertiary);font-size:.7rem;direction:ltr;text-align:start}
.hsw-error-card-btn{align-self:flex-start;display:inline-flex;align-items:center;justify-content:center;min-height:28px;padding:0 12px;border:1px solid var(--ui-stroke-secondary);border-radius:8px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.76rem;cursor:pointer}
.hsw-error-card-btn:hover{background:var(--ui-row-hover-background);border-color:var(--ui-accent)}
.hsw-error-card-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}

/* ── Binary & rename cards + diff hunk windowing ── */
.hsw-binary-card,.hsw-rename-card{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0;padding:6px 8px;border:1px dashed var(--ui-stroke-tertiary);border-radius:8px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.72rem;text-align:start}
.hsw-binary-ico{color:var(--ui-text-quaternary)}
.hsw-binary-title{font-weight:600;color:var(--ui-text-primary)}
.hsw-binary-hint{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-rename-from{color:var(--ui-text-quaternary);text-decoration:line-through;min-width:0;overflow:hidden;text-overflow:ellipsis}
.hsw-rename-to{color:var(--ui-text-primary);min-width:0;overflow:hidden;text-overflow:ellipsis}
.hsw-rename-arrow{color:var(--ui-accent);flex:none}
.hsw-diff-more{display:flex;align-items:center;gap:8px;justify-content:space-between;flex-wrap:wrap;padding:4px 6px 0;border-top:1px dashed var(--ui-stroke-tertiary);font-size:.7rem}
.hsw-diff-more .hsw-link{background:none;border:0;padding:0;color:var(--ui-accent);cursor:pointer;font-size:.72rem}

/* ── Settings ▸ Plugins page ── */
.hsw-settings{display:flex;flex-direction:column;gap:14px;min-width:0;max-width:100%}
.hsw-settings-head{display:flex;flex-direction:column;gap:2px;min-width:0}
.hsw-settings-title{font-weight:600;font-size:.92rem;color:var(--ui-text-primary)}
.hsw-settings-version{font-size:.74rem;overflow-wrap:anywhere}
.hsw-settings-notice{padding:8px 10px;border:1px solid color-mix(in srgb,var(--ui-yellow) 40%,var(--ui-stroke-tertiary));border-radius:8px;background:color-mix(in srgb,var(--ui-yellow) 10%,var(--ui-bg-elevated));color:var(--ui-text-secondary);font-size:.75rem}
.hsw-settings-group{display:flex;flex-direction:column;gap:8px;min-width:0}
.hsw-settings-hint{font-size:.72rem;min-width:0}
.hsw-settings-row{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;min-width:0;padding:8px 0;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-settings-row:first-of-type{border-top:0}
.hsw-settings-row-label{display:flex;flex-direction:column;gap:2px;min-width:0;flex:1 1 auto}
.hsw-settings-label{font-size:.78rem;font-weight:600;color:var(--ui-text-primary)}
.hsw-settings-desc{font-size:.7rem;line-height:1.35;max-width:52ch}
.hsw-settings-row-control{display:flex;align-items:center;justify-content:flex-end;gap:6px;flex:0 0 auto;max-width:60%}
.hsw-settings-choices{display:flex;align-items:center;gap:4px;flex-wrap:wrap;justify-content:flex-end}
.hsw-settings-pill{min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-secondary);font-size:.7rem;cursor:pointer}
.hsw-settings-pill.is-on{border-color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 18%,transparent);color:var(--ui-text-primary)}
.hsw-settings-pill:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-settings-toggle{min-width:64px;min-height:24px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-tertiary);color:var(--ui-text-tertiary);font-size:.7rem;cursor:pointer}
.hsw-settings-toggle.is-on{border-color:var(--ui-green);background:color-mix(in srgb,var(--ui-green) 18%,transparent);color:var(--ui-text-primary)}
.hsw-settings-input{min-width:0;width:190px;max-width:100%;min-height:26px;padding:2px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.76rem}
.hsw-settings-input:disabled{opacity:.6;cursor:not-allowed}
.hsw-settings-input:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-settings-textarea{width:260px;resize:vertical;line-height:1.35}
.hsw-settings-advanced-toggle{display:flex;align-items:center;gap:8px;width:100%;min-width:0;min-height:30px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.78rem;font-weight:600;text-align:start;cursor:pointer}
.hsw-settings-advanced-toggle:hover{background:var(--ui-row-hover-background)}
.hsw-settings-advanced-toggle:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-settings-caret{color:var(--ui-text-quaternary);flex:none}
.hsw-settings-advanced{display:flex;flex-direction:column;gap:8px;padding-top:4px;min-width:0}
.hsw-settings-advanced-list{display:flex;flex-direction:column;gap:0;min-width:0}
.hsw-settings-foot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding-top:8px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-settings-btn{min-height:28px;padding:0 12px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--ui-bg-tertiary);color:var(--ui-text-primary);font-size:.76rem;cursor:pointer}
.hsw-settings-btn.is-primary{border-color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 22%,var(--ui-bg-tertiary))}
.hsw-settings-btn:disabled{opacity:.5;cursor:default}
.hsw-settings-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-settings-status{font-size:.72rem;color:var(--ui-text-tertiary);min-width:0;overflow-wrap:anywhere}
.hsw-settings-status.is-error{color:var(--ui-red)}
.hsw-settings-status.is-saved{color:var(--ui-green)}

/* ── RTL mirroring: the cockpit container carries dir=rtl, everything below mirrors with it ── */
[dir="rtl"] .hsw-root,[dir="rtl"] .hsw-panel{direction:rtl}
[dir="rtl"] .hsw-band-caret,[dir="rtl"] .hsw-file-caret,[dir="rtl"] .hsw-settings-caret,[dir="rtl"] .hsw-rename-arrow,[dir="rtl"] .hsw-past-row-open,[dir="rtl"] .hsw-epoch-arrow{transform:scaleX(-1)}
/* the timeline/scrubber axis is time: it stays LTR-ordered (labels isolate themselves) */
[dir="rtl"] .hsw-prog-track,[dir="rtl"] .hsw-rubric-bar{direction:rtl}
[dir="rtl"] .hsw-prog-fill{transform-origin:right center}
[dir="rtl"] :is(.hsw-band,.hsw-btn,.hsw-badge-chip,.hsw-av-bubble,.hsw-matrix-name,.hsw-hex-title,.hsw-hive-cell-title,.hsw-status-pill,.hsw-status-expand,.hsw-band-retry,.hsw-window-more-btn){line-height:1.45}
[dir="rtl"] .hsw-band,[dir="rtl"] .hsw-status-pill,[dir="rtl"] .hsw-tab,[dir="rtl"] .hsw-filter-pill,[dir="rtl"] .hsw-settings-pill,[dir="rtl"] .hsw-settings-toggle{padding-inline:10px;padding-block:0}
[dir="rtl"] .hsw-settings-row-label,[dir="rtl"] .hsw-settings-head,[dir="rtl"] .hsw-error-card,[dir="rtl"] .hsw-rename-card,[dir="rtl"] .hsw-binary-card{text-align:start}
[dir="rtl"] .hsw-settings-row-control,[dir="rtl"] .hsw-settings-choices{justify-content:flex-start}
[dir="rtl"] .hsw-diff-more{flex-direction:row-reverse}
[dir="rtl"] .hsw-mono{letter-spacing:0}

/* ── Responsive breakpoints & keyboard/ARIA controls ── */
.hsw-body:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-2px;border-radius:4px}
@media (prefers-reduced-motion: reduce){
  .hsw-tab{transition:none}
}

@media (max-width: 720px){
  .hsw-panel{max-height:none;border-radius:10px}
  .hsw-head{padding-inline:8px}
  .hsw-toolbar{flex-wrap:wrap;gap:6px;padding-inline:8px}
  .hsw-toolbar .hsw-search{flex:1 1 100%;max-width:none}
  .hsw-triage-bar{flex-wrap:nowrap;overflow-x:auto;max-width:100%;scrollbar-width:thin}
  .hsw-tabs{overflow-x:auto;scrollbar-width:thin}
  .hsw-files-gallery{grid-template-columns:repeat(2,minmax(0,1fr))}
  .hsw-ws-grid,.hsw-team-grid{grid-template-columns:minmax(0,1fr)}
  .hsw-drawer,.hsw-palette-dialog,.hsw-past-drawer{max-width:min(96vw,720px)}
}
@media (max-width: 480px){
  .hsw-panel{height:auto!important;min-height:0;max-height:none;border-radius:8px}
  .hsw-panel .hsw-resize{display:none}
  .hsw-tab{min-height:34px;padding-inline:6px;font-size:.72rem}
  .hsw-band,.hsw-status-pill{min-height:32px}
  .hsw-files-gallery{grid-template-columns:minmax(0,1fr)}
  .hsw-diff-split-row{grid-template-columns:minmax(0,1fr)}
  .hsw-diff-split-cell+.hsw-diff-split-cell{border-inline-start:0;border-top:1px solid var(--ui-stroke-tertiary)}
  .hsw-settings-row{flex-direction:column;align-items:stretch;gap:6px}
  .hsw-settings-row-control{max-width:100%;justify-content:flex-start}
  .hsw-settings-input,.hsw-settings-textarea{width:100%}
  .hsw-settings-choices{justify-content:flex-start}
  .hsw-settings-btn,.hsw-error-card-btn{min-height:34px}
  .hsw-error-card-btn{width:100%}
  .hsw-rename-card,.hsw-binary-card{gap:6px}
  .hsw-drawer,.hsw-palette-dialog,.hsw-past-drawer{max-width:100vw;border-radius:0}
}

.hsw-finops-hud{display:flex;flex-direction:column;gap:4px;padding:8px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--ui-bg-tertiary);min-width:0}
.hsw-finops-head{display:flex;align-items:center;gap:8px;min-width:0}
.hsw-finops-meta{font-size:.64rem;color:var(--ui-text-tertiary);overflow-wrap:anywhere}
.hsw-finops-seats{display:flex;flex-direction:column;gap:2px;min-width:0}
.hsw-finops-seat{display:flex;align-items:center;gap:8px;font-size:.66rem;min-width:0;overflow-wrap:anywhere}
.hsw-finops-seat-role{font-weight:600;color:var(--ui-text-secondary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.hsw-diag-banner{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:5px 12px;border-bottom:1px solid var(--ui-stroke-tertiary);font-size:.7rem;line-height:1.35;background:var(--ui-bg-secondary);color:var(--ui-text-secondary)}
.hsw-diag-banner.is-waiting{background:color-mix(in srgb,var(--ui-accent) 7%,var(--ui-bg-secondary))}
.hsw-diag-banner.is-config-warn{background:color-mix(in srgb,var(--ui-yellow,#d9a441) 12%,var(--ui-bg-secondary));border-bottom-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 40%,transparent)}
.hsw-diag-k{font-weight:650;color:var(--ui-text-primary);white-space:nowrap}
.hsw-diag-banner.is-config-warn .hsw-diag-k{color:var(--hsw-warn-fg)}
.hsw-diag-body{min-width:0;overflow-wrap:anywhere}

.hsw-board-v2{min-width:0}
.hsw-board2-tools{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-inline-start:auto}
.hsw-log-toggle{display:inline-flex;align-items:center;gap:2px;padding:2px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:var(--ui-bg-secondary)}
.hsw-log-toggle button{appearance:none;border:0;background:transparent;color:var(--ui-text-tertiary);font-size:.64rem;padding:2px 8px;border-radius:999px;cursor:pointer}
.hsw-log-toggle button.is-on{background:var(--ui-bg-quaternary);color:var(--ui-text-primary);font-weight:650}
.hsw-log-toggle button:focus-visible,.hsw-channel-tab:focus-visible,.hsw-thread-pill:focus-visible,.hsw-wrap-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-board2-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:0 14px 6px;min-width:0}
.hsw-channel-tabs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-channel-tab{appearance:none;border:1px solid var(--ui-stroke-tertiary);background:transparent;color:var(--ui-text-tertiary);font-size:.64rem;padding:2px 8px;border-radius:999px;cursor:pointer;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-channel-tab.is-on{border-color:var(--ui-accent);color:var(--ui-text-primary);background:color-mix(in srgb,var(--ui-accent) 12%,transparent)}
.hsw-channel-count{font-family:var(--ui-font-mono,ui-monospace,monospace);opacity:.72;margin-inline-start:4px}
.hsw-wrap-btn{appearance:none;border:1px solid var(--ui-stroke-tertiary);background:transparent;color:var(--ui-text-secondary);font-size:.64rem;padding:2px 8px;border-radius:999px;cursor:pointer}
.hsw-wrap-btn:hover{border-color:var(--ui-accent);color:var(--ui-text-primary)}
.hsw-board-wrap-note{padding:0 14px 4px;font-size:.64rem;color:var(--ui-text-tertiary)}
.hsw-mention-badge,.hsw-cc-badge{max-width:100%;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 6px;border-radius:4px;font-size:.6rem;border:1px solid var(--ui-stroke-tertiary)}
.hsw-mention-badge{color:var(--ui-accent);background:color-mix(in srgb,var(--ui-accent) 9%,transparent)}
.hsw-cc-badge{color:var(--ui-text-tertiary);background:var(--ui-bg-quaternary);font-style:italic}
.hsw-board-signals{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:5px;min-width:0}
.hsw-reaction-row{display:inline-flex;align-items:center;flex-wrap:wrap;gap:4px}
.hsw-reaction-chip{display:inline-flex;align-items:center;gap:3px;font-size:.6rem;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-tertiary);background:var(--ui-bg-secondary)}
.hsw-reaction-chip.is-approved{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 35%,transparent)}
.hsw-reaction-chip.is-veto{color:var(--ui-red,rgb(207,45,86));border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 35%,transparent)}
.hsw-reaction-chip.is-hold{color:var(--hsw-warn-fg);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-delivery-badge{font-size:.6rem;padding:1px 6px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-tertiary)}
.hsw-delivery-badge.is-delivered{border-color:color-mix(in srgb,var(--ui-accent) 35%,transparent);color:var(--ui-accent)}
.hsw-delivery-badge.is-acted{color:var(--ui-green,rgb(31,138,101));border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 35%,transparent)}
.hsw-delivery-track{display:inline-flex;align-items:center;gap:3px;font-size:.6rem}
.hsw-delivery-step{opacity:.42;padding:0 3px;border-radius:3px;border:1px solid transparent}
.hsw-delivery-step.is-on{opacity:1;color:var(--ui-text-secondary);border-color:var(--ui-stroke-tertiary)}
.hsw-alert-banner{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:4px 0 2px;padding:4px 8px;border-radius:6px;border:1px solid color-mix(in srgb,var(--ui-yellow,#d9a441) 45%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 10%,transparent);color:var(--hsw-warn-fg);font-size:.68rem;font-weight:650}
.hsw-alert-hint{font-weight:400;color:var(--ui-text-tertiary)}
.hsw-board-card.is-discovery_alert{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 7%,transparent)}
.hsw-handoff-card,.hsw-contract-card{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-top:5px;padding:5px 8px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);font-size:.66rem;min-width:0}
.hsw-kind-card-label{font-weight:650;color:var(--ui-text-primary)}
.hsw-kind-card-chip{padding:1px 6px;border-radius:4px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-tertiary);font-size:.6rem;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-contract-card.is-approved{border-color:color-mix(in srgb,var(--ui-green,rgb(31,138,101)) 38%,transparent)}
.hsw-contract-card.is-vetoed{border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 38%,transparent)}
.hsw-contract-status.is-approved{color:var(--ui-green,rgb(31,138,101))}
.hsw-contract-status.is-vetoed{color:var(--ui-red,rgb(207,45,86))}
.hsw-contract-status.is-pending{color:var(--hsw-warn-fg)}
.hsw-thread-block{display:flex;flex-direction:column;gap:4px;min-width:0}
.hsw-thread-pill{appearance:none;display:inline-flex;align-items:center;gap:6px;align-self:flex-start;max-width:100%;border:1px dashed var(--ui-stroke-tertiary);background:var(--ui-bg-secondary);color:var(--ui-text-secondary);font-size:.68rem;padding:3px 9px;border-radius:999px;cursor:pointer}
.hsw-thread-pill.is-huddle{border-color:color-mix(in srgb,var(--ui-accent) 40%,transparent);color:var(--ui-accent)}
.hsw-thread-pill.is-full{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 45%,transparent)}
.hsw-thread-caret{font-size:.6rem;opacity:.75}
.hsw-thread-count{font-family:var(--ui-font-mono,ui-monospace,monospace);font-size:.6rem;color:var(--ui-text-tertiary)}
.hsw-thread-body{display:flex;flex-direction:column;gap:6px;padding-inline-start:10px;border-inline-start:2px solid var(--ui-stroke-tertiary);min-width:0}
.hsw-board-tech{display:flex;flex-wrap:wrap;gap:4px 10px;margin-top:5px;padding:5px 8px;border-radius:6px;border:1px dashed var(--ui-stroke-tertiary);font-family:var(--ui-font-mono,ui-monospace,monospace);font-size:.6rem;color:var(--ui-text-tertiary);min-width:0;word-break:break-word}
.hsw-tech-cell{max-width:100%;overflow-wrap:anywhere}

/* ── Header [⋯] overflow menu + Placement switcher (Pillar 4 + Pillar 5) ─── */
.hsw-head-menu-wrap{position:relative;display:inline-flex;align-items:center;flex:none}
.hsw-head-more-btn.is-open{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-head-menu{position:absolute;top:calc(100% + 4px);inset-inline-end:0;z-index:9000;min-width:208px;display:flex;flex-direction:column;gap:2px;padding:5px;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-elevated) 96%,var(--hsw-chip-bg-mix));box-shadow:0 14px 36px rgba(0,0,0,.48)}
.hsw-head-menu-group{display:flex;flex-direction:column;gap:1px}
.hsw-head-menu-label{padding:4px 8px 2px;font-size:.58rem;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:var(--ui-text-quaternary)}
.hsw-head-menu-item{appearance:none;display:flex;align-items:center;gap:7px;width:100%;padding:6px 8px;border:0;border-radius:6px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:.71rem;line-height:1.25;text-align:start;cursor:pointer}
.hsw-head-menu-item:hover,.hsw-head-menu-item:focus-visible{background:var(--ui-row-hover-background);color:var(--ui-text-primary);outline:none}
.hsw-head-menu-item.is-active{color:var(--ui-text-primary);font-weight:600}
.hsw-head-menu-check{width:12px;flex:none;text-align:center;color:var(--ui-accent);font-weight:700}
.hsw-head-menu-item .hsw-kbd{margin-inline-start:auto}
.hsw-head-menu-sep{height:1px;margin:3px 4px;background:var(--ui-stroke-tertiary)}
.hsw-head-menu-meta{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 8px;font-size:.64rem}

/* ── Layer 5: collapsible <details> Power-User Drawer ────────────────────── */
.hsw-details-drawer{border:1px solid var(--ui-stroke-tertiary);border-radius:9px;background:color-mix(in srgb,var(--ui-bg-secondary) 75%,var(--hsw-chip-bg-mix));min-width:0;overflow:hidden}
.hsw-details-summary{display:flex;align-items:center;gap:6px;height:28px;padding:0 10px;font-size:.67rem;font-weight:600;color:var(--ui-text-tertiary);cursor:pointer;list-style:none;user-select:none}
.hsw-details-summary::-webkit-details-marker{display:none}
.hsw-details-summary:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-details-summary::after{content:'›';margin-inline-start:auto;color:var(--ui-text-quaternary);transition:transform .14s ease}
.hsw-details-drawer[open] .hsw-details-summary::after{transform:rotate(90deg)}
.hsw-details-summary.is-warn{color:var(--hsw-warn-fg)}
.hsw-details-dot{width:6px;height:6px;border-radius:999px;background:var(--ui-yellow,#d9a441);flex:none}
.hsw-details-meta{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;font-weight:400}
.hsw-details-body{display:flex;flex-direction:column;gap:8px;padding:8px 10px;border-top:1px solid var(--ui-stroke-tertiary)}

/* ── Dark-mode RoomComposer styles ───────────────────────────────────────── */
.hsw-room-composer{display:flex;flex-direction:column;gap:6px;padding:8px 14px;border-top:1px solid var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-bg-secondary) 86%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-room-composer-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0}
.hsw-search:focus-within{border-color:var(--ui-accent);box-shadow:0 0 0 1px var(--ui-accent)}
.hsw-crumb-iter,.hsw-mission-lbl,.hsw-stat-val,.hsw-section-label-inline{color:var(--ui-text-tertiary)}
@container hsw-panel (max-width: 380px){
  .hsw-live-badge{width:18px;height:18px;padding:0;justify-content:center;border-radius:999px;margin-inline-end:0}
}
@media (max-width: 420px){
  .hsw-say{flex-wrap:wrap}
  .hsw-say-state{flex:1 1 100%}
}
.hsw-room-targets{display:flex;gap:4px;flex-wrap:wrap;min-width:0}
.hsw-room-composer input,.hsw-room-composer textarea{background:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);border:1px solid var(--ui-stroke-tertiary);border-radius:7px;padding:6px 9px;font:inherit;font-size:.74rem;outline:none}
.hsw-room-composer input:focus,.hsw-room-composer textarea:focus{border-color:var(--ui-accent)}
.hsw-room-composer button[type="submit"],.hsw-room-send{background:var(--ui-accent);color:var(--hsw-fg-on-accent);border:0;border-radius:7px;padding:5px 11px;font-size:.71rem;font-weight:650;cursor:pointer}
.hsw-room-composer button:disabled{opacity:.48;cursor:default}

/* ── Multi-placement responsive layout (sidecar / composer / chat) ───────── */
[data-hsw-placement="sidecar"]{display:flex;flex-direction:column;height:100%;min-width:22rem;max-width:100%;min-height:0}
[data-hsw-placement="sidecar"] .hsw-panel{flex:1 1 auto;height:100%;max-height:none;min-height:0;border-radius:0;border-inline:0;border-bottom:0;box-shadow:none}
[data-hsw-placement="sidecar"] .hsw-resize{display:none}
[data-hsw-placement="chat"]{pointer-events:auto;max-width:100%;width:100%}
[data-hsw-placement="chat"] .hsw-panel{max-height:min(64vh,540px);box-shadow:0 18px 46px rgba(0,0,0,.52)}
[data-hsw-placement="composer"] .hsw-panel{max-height:78vh}

/* ── Members card/matrix a11y + Mascot Studio trigger + Flamegraph + Fork ─── */
.hsw-mascot-studio-btn{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;padding:0;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--ui-accent);font-size:.72rem;line-height:1;cursor:pointer;flex:none}
.hsw-mascot-studio-btn:hover,.hsw-mascot-studio-btn:focus-visible{background:color-mix(in srgb,var(--ui-accent) 14%,transparent);border-color:color-mix(in srgb,var(--ui-accent) 36%,transparent);outline:none}
.hsw-matrix-hit{appearance:none;display:flex;align-items:center;gap:6px;flex:1 1 auto;min-width:0;padding:0;border:0;background:transparent;color:inherit;font:inherit;text-align:start;cursor:pointer}
.hsw-matrix-hit:focus-visible,.hsw-member-name-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px;border-radius:4px}
.hsw-member-name-btn{appearance:none;padding:0;border:0;background:transparent;color:var(--ui-text-primary);font:inherit;font-weight:600;text-align:start;cursor:pointer;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-member-name-btn:hover{color:var(--ui-accent)}
.hsw-flame-toolbar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:4px 0 6px;min-width:0}
.hsw-flame-row.is-error .hsw-flame-fill{background:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 30%,transparent);border-color:color-mix(in srgb,var(--ui-red,rgb(207,45,86)) 65%,transparent);color:var(--ui-red,rgb(207,45,86))}
.hsw-flame-row.is-ancestor{opacity:.78}
.hsw-flame-row.is-ancestor .hsw-flame-fill{border-style:dashed}
.hsw-fork-status.is-err{color:var(--ui-red,rgb(207,45,86));font-size:.68rem;font-weight:600}

/* ── Iteration 1D: Standard dark-theme button system ─────────────────────── */
.hsw-btn{display:inline-flex;align-items:center;justify-content:center;gap:5px;height:26px;padding:0 10px;border-radius:7px;border:1px solid var(--ui-stroke-secondary);background:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);font:inherit;font-size:.71rem;font-weight:600;line-height:1;cursor:pointer;white-space:nowrap;transition:background-color .12s ease,border-color .12s ease,color .12s ease}
.hsw-btn:hover:not(:disabled){background:var(--ui-row-hover-background);border-color:var(--ui-stroke-primary)}
.hsw-btn:focus-visible{outline:2px solid var(--ui-accent);outline-offset:1px}
.hsw-btn:disabled{opacity:.48;cursor:default}
.hsw-btn-primary{background:var(--ui-accent);border-color:var(--ui-accent);color:var(--hsw-fg-on-accent)}
.hsw-btn-primary:hover:not(:disabled){filter:brightness(1.08);background:var(--ui-accent);border-color:var(--ui-accent)}
.hsw-btn-danger{border-color:color-mix(in srgb,var(--hsw-bad-fg) 55%,transparent);background:color-mix(in srgb,var(--hsw-bad-fg) 14%,transparent);color:var(--hsw-bad-fg)}
.hsw-btn-danger:hover:not(:disabled){background:color-mix(in srgb,var(--hsw-bad-fg) 24%,transparent);border-color:color-mix(in srgb,var(--hsw-bad-fg) 75%,transparent)}
.hsw-btn-ghost{background:transparent;border-color:transparent;color:var(--ui-text-secondary)}
.hsw-btn-ghost:hover:not(:disabled){background:var(--ui-row-hover-background);color:var(--ui-text-primary)}

/* ── Neutral cancelled status (never green ✓) ────────────────────────────── */
.hsw-dot-cancelled{display:inline-flex;align-items:center;justify-content:center;width:12px;height:12px;font-size:.66rem;line-height:1;color:var(--ui-text-tertiary);flex:none}
.hsw-av-bubble.is-st-cancelled{border-color:var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-text-tertiary) 12%,transparent);color:var(--ui-text-secondary)}
.hsw-chip.is-cancelled{border-color:var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-text-tertiary) 12%,transparent);color:var(--ui-text-secondary)}
.hsw-paused-scope.is-watchdog-active{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 55%,transparent)}

/* ── Attention Zones (collapsed summary, dark theme, capped) ─────────────── */
.hsw-attn-zones{display:flex;flex-direction:column;gap:8px;padding:8px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-secondary) 82%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-attn-zones.is-collapsible{padding:0;overflow:hidden}
.hsw-attn-summary{display:flex;align-items:center;gap:6px;padding:7px 10px;cursor:pointer;list-style:none;user-select:none}
.hsw-attn-summary::-webkit-details-marker{display:none}
.hsw-attn-summary:hover{background:var(--ui-row-hover-background)}
.hsw-attn-summary::after{content:'›';margin-inline-start:auto;color:var(--ui-text-quaternary);transition:transform .14s ease}
.hsw-attn-zones[open]>.hsw-attn-summary::after{transform:rotate(90deg)}
[dir="rtl"] .hsw-attn-summary::after{transform:scaleX(-1)}
[dir="rtl"] .hsw-attn-zones[open]>.hsw-attn-summary::after{transform:scaleX(-1) rotate(90deg)}
.hsw-attn-summary-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0;flex:1 1 auto}
.hsw-attn-title{font-size:.72rem;font-weight:650;color:var(--ui-text-primary)}
.hsw-attn-count-pill{display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border-radius:999px;font-size:.63rem;font-weight:600;border:1px solid var(--ui-stroke-tertiary);white-space:nowrap}
.hsw-attn-count-pill.is-red{color:var(--hsw-bad-fg);background:color-mix(in srgb,var(--hsw-bad-fg) 12%,transparent);border-color:color-mix(in srgb,var(--hsw-bad-fg) 42%,transparent)}
.hsw-attn-count-pill.is-yellow{color:var(--hsw-warn-fg);background:color-mix(in srgb,var(--ui-yellow,#d9a441) 12%,transparent);border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 42%,transparent)}
.hsw-attn-count-pill.is-green{color:var(--hsw-good-fg);background:color-mix(in srgb,var(--hsw-good-fg) 12%,transparent);border-color:color-mix(in srgb,var(--hsw-good-fg) 42%,transparent)}
.hsw-attn-body{display:flex;flex-direction:column;gap:8px;padding:0 10px 10px;border-top:1px solid var(--ui-stroke-tertiary)}
.hsw-attn-zone{display:flex;flex-direction:column;gap:4px;padding:6px 8px;border-radius:8px;border:1px solid var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-bg-tertiary) 65%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-attn-zone.is-red{border-color:color-mix(in srgb,var(--hsw-bad-fg) 40%,transparent)}
.hsw-attn-zone.is-yellow{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 35%,transparent)}
.hsw-attn-zone.is-green{border-color:color-mix(in srgb,var(--hsw-good-fg) 35%,transparent)}
.hsw-attn-zone-head{font-size:.68rem;font-weight:650;color:var(--ui-text-secondary)}
.hsw-attn-zone-details{border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-tertiary) 45%,var(--hsw-chip-bg-mix));overflow:hidden}
.hsw-attn-zone-details>summary{padding:6px 9px;font-size:.68rem;font-weight:600;color:var(--ui-text-secondary);cursor:pointer;list-style:none}
.hsw-attn-zone-details>summary::-webkit-details-marker{display:none}
.hsw-attn-zone-details>summary:hover{background:var(--ui-row-hover-background)}
.hsw-attn-zone-details .hsw-attn-zone{border:0;border-top:1px solid var(--ui-stroke-tertiary);border-radius:0}
.hsw-attn-zone-list,.hsw-attn-parked-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:3px}
.hsw-attn-item{font-size:.68rem;line-height:1.35;color:var(--ui-text-secondary);padding:3px 0;border-bottom:1px solid color-mix(in srgb,var(--ui-stroke-tertiary) 45%,transparent);overflow-wrap:anywhere}
.hsw-attn-item:last-child{border-bottom:0}
.hsw-attn-item strong{color:var(--ui-text-primary);font-weight:600}
.hsw-attn-parked{padding:0}
.hsw-attn-parked-list{padding:4px 9px 8px;font-size:.66rem;color:var(--ui-text-tertiary)}
.hsw-attn-chips{display:flex;flex-wrap:wrap;gap:6px;padding-top:4px}
.hsw-attn-chip{flex:none}
.hsw-attn-stopped-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-secondary) 75%,var(--hsw-chip-bg-mix));font-size:.68rem;color:var(--ui-text-tertiary)}

/* ── First-class Workstreams panel (.hsw-ws-fc-*) ────────────────────────── */
.hsw-ws-firstclass{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-ws-fc-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(260px,100%),1fr));gap:8px;min-width:0}
.hsw-ws-fc-card{display:flex;flex-direction:column;gap:6px;padding:9px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:9px;background:color-mix(in srgb,var(--ui-bg-secondary) 85%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-ws-fc-card.is-locked{border-color:color-mix(in srgb,var(--ui-yellow,#d9a441) 42%,transparent)}
.hsw-ws-fc-card.is-verified{border-color:color-mix(in srgb,var(--hsw-good-fg) 42%,transparent)}
.hsw-ws-fc-top{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}
.hsw-ws-fc-title{font-size:.74rem;font-weight:650;color:var(--ui-text-primary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsw-ws-fc-meta,.hsw-ws-fc-globs,.hsw-ws-fc-gate,.hsw-ws-fc-actions{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:.65rem;min-width:0}
.hsw-ws-fc-state,.hsw-ws-fc-verified{font-size:.6rem}
.hsw-ws-fc-verified.is-ok{background:color-mix(in srgb,var(--hsw-good-fg) 16%,transparent);color:var(--hsw-good-fg)}
.hsw-ws-fc-verified.is-muted{background:color-mix(in srgb,var(--ui-text-tertiary) 12%,transparent);color:var(--ui-text-tertiary)}
.hsw-ws-fc-note{font-size:.66rem;padding:2px 4px}
.hsw-ws-fc-landed{font-size:.66rem;padding:4px 8px;border:1px dashed var(--ui-stroke-tertiary);border-radius:7px}

/* ── Outbox tray (.hsw-outbox*) ──────────────────────────────────────────── */
.hsw-outbox{display:flex;flex-direction:column;gap:8px;padding:9px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:10px;background:color-mix(in srgb,var(--ui-bg-secondary) 82%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-outbox-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:.72rem;min-width:0}
.hsw-outbox-cards{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-outbox-card{display:flex;flex-direction:column;gap:5px;padding:7px 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-tertiary) 75%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-outbox-card.is-resolved{opacity:.68}
.hsw-outbox-card-head{display:flex;align-items:center;gap:6px;min-width:0}
.hsw-outbox-title{font-size:.71rem;color:var(--ui-text-primary);flex:1 1 auto;min-width:0}
.hsw-outbox-edit{width:100%;padding:5px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:color-mix(in srgb,var(--ui-bg-elevated) 85%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);font-size:.67rem;outline:none}
.hsw-outbox-edit:focus{border-color:var(--ui-accent)}
.hsw-outbox-cmd{font-size:.66rem;color:var(--ui-text-tertiary);overflow-wrap:anywhere}
.hsw-outbox-diff{font-size:.65rem;min-width:0}
.hsw-outbox-actions{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.hsw-outbox-note{font-size:.65rem}

/* ── Dynamic scale pagination & summary bars ─────────────────────────────── */
.hsw-section-head-row{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 8px;min-width:0}
.hsw-scale-summary{font-size:.62rem;color:var(--ui-text-tertiary)}
.hsw-scale-search{width:100%;height:26px;padding:0 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:color-mix(in srgb,var(--ui-bg-tertiary) 88%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);font:inherit;font-size:.7rem;outline:none}
.hsw-scale-search:focus{border-color:var(--ui-accent)}
.hsw-more-bar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:4px 0 2px}
.hsw-more-btn{appearance:none;height:24px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:color-mix(in srgb,var(--ui-bg-tertiary) 85%,var(--hsw-chip-bg-mix));color:var(--ui-text-secondary);font:inherit;font-size:.66rem;font-weight:600;cursor:pointer;white-space:nowrap}
.hsw-more-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary);border-color:var(--ui-stroke-secondary)}
.hsw-more-btn.hsw-more-link{border-color:transparent;background:transparent;color:var(--ui-accent)}
.hsw-ws-filter-more{color:var(--ui-accent)}

.hsw-ws-row-main{display:flex;align-items:center;flex-wrap:wrap;gap:4px 6px;width:100%;min-width:0;flex:1 1 auto}
.hsw-ws-row-sub{display:flex;align-items:center;flex-wrap:wrap;gap:4px 8px;width:100%;min-width:0;padding-inline-start:15px}
.hsw-paused-summary{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--hsw-sink-1);min-width:0}
.hsw-paused-summary-meta{display:flex;align-items:center;flex-wrap:wrap;gap:5px 8px;font-size:.64rem;min-width:0}
.hsw-paused-steps{display:flex;flex-wrap:wrap;gap:4px;min-width:0}
.hsw-paused-step-chip{display:inline-flex;align-items:center;gap:2px;max-width:100%;padding:1px 6px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:var(--ui-bg-secondary);font-size:.62rem;color:var(--ui-text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

/* ── 22rem (352px–460px) Sidecar ergonomics ──────────────────────────────── */
@container hsw-root (max-width: 460px){
  .hsw-head{padding-inline:10px 8px;gap:6px}
  .hsw-head-scope{display:none}
  .hsw-tabs{overflow-x:auto;scrollbar-width:none;white-space:nowrap;gap:8px;padding-inline:10px}
  .hsw-tabs::-webkit-scrollbar{display:none}
  .hsw-ws-top{flex-direction:column;flex-wrap:nowrap;gap:4px 6px}
  .hsw-ws-row-main{flex:0 0 auto;width:100%;min-width:0}
  .hsw-ws-top>.hsw-spacer{display:none}
  .hsw-toolbar:not(.is-filters-open) .hsw-board2-tools{display:none}
  .hsw-toolbar.is-filters-open{flex-wrap:wrap;gap:6px}
  .hsw-ws-filter-bar{flex-wrap:wrap}
  .hsw-past-toolbar{flex-wrap:wrap;gap:6px}
  .hsw-past-toolbar .hsw-search,.hsw-past-toolbar input[type="search"]{flex:1 1 100%;order:99}
  .hsw-outbox-head,.hsw-attn-summary-bar{gap:5px}
  .hsw-diff-wrap{max-width:100%;overflow-wrap:anywhere}
}

/* ── Iteration 2B: Mascot Matrix LOD thumbnails (pixel-crisp <img>) ──────── */
.hsw-av-thumb{display:block;width:100%;height:100%;object-fit:contain;image-rendering:pixelated;image-rendering:crisp-edges;pointer-events:none;user-select:none}
/* ── v0.35.2 Lane F13: neutral cancelled state & flamegraph diagnostics ──── */
.hsw-member-card.is-cancelled{border-color:color-mix(in srgb,var(--ui-stroke-secondary) 80%,transparent);opacity:.86}
.hsw-member-state.is-cancelled{background:var(--hsw-sink-2);border-color:var(--ui-stroke-secondary);color:var(--ui-text-secondary)}
.hsw-triage-pill.is-cancelled.is-on{border-color:var(--ui-stroke-primary);color:var(--ui-text-primary);background:var(--hsw-sink-2)}
.hsw-matrix-av-ring.is-cancelled{border-color:var(--ui-stroke-secondary);opacity:.78;filter:saturate(.4)}
.hsw-flame-badge{font-size:.66rem;padding:1px 6px;border-radius:999px;border:1px solid var(--ui-stroke-tertiary);color:var(--ui-text-secondary)}
.hsw-flame-error{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 8px;margin-bottom:6px;border-radius:7px;border:1px solid color-mix(in srgb,var(--hsw-bad-fg) 42%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--hsw-bad-fg) 8%,var(--ui-bg-secondary));color:var(--hsw-bad-fg);font-size:.72rem}

/* ── Iteration 2B: Full CSS coverage for all emitted .hsw-* classes ──────── */
.hsw-diff-review{display:flex;flex-direction:column;gap:6px;margin-top:6px;padding:7px 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-secondary) 84%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-diff-review-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:.69rem;color:var(--ui-text-secondary)}
.hsw-diff-review-actions{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.hsw-diff-quick-edit{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px dashed var(--ui-stroke-secondary);border-radius:7px;background:color-mix(in srgb,var(--ui-bg-tertiary) 72%,var(--hsw-chip-bg-mix))}
.hsw-diff-comment-box{display:flex;flex-direction:column;gap:5px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:color-mix(in srgb,var(--ui-bg-tertiary) 80%,var(--hsw-chip-bg-mix))}
.hsw-diff-comment-input{width:100%;min-height:48px;padding:6px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:color-mix(in srgb,var(--ui-bg-elevated) 88%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);font:inherit;font-size:.7rem;resize:vertical;outline:none}
.hsw-diff-comment-input:focus{border-color:var(--ui-accent)}
.hsw-diff-comment-list,.hsw-diff-comments{display:flex;flex-direction:column;gap:4px;font-size:.67rem;color:var(--ui-text-secondary);min-width:0}
.hsw-diff-note{font-size:.65rem;color:var(--ui-text-tertiary);overflow-wrap:anywhere}
.hsw-diff-line-selectable{cursor:pointer}
.hsw-prose-diff{display:flex;flex-direction:column;gap:8px;padding:8px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-secondary) 86%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-prose-diff-new{font-size:.72rem;line-height:1.45;color:var(--ui-text-primary);overflow-wrap:anywhere}
.hsw-prose-diff-old{padding-top:6px;border-top:1px dashed var(--ui-stroke-tertiary);font-size:.67rem;color:var(--ui-text-tertiary)}
.hsw-prose-diff-old-h{font-size:.6rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--ui-text-quaternary);margin-bottom:3px}
.hsw-prose-diff-old-list{margin:0;padding-inline-start:16px;display:flex;flex-direction:column;gap:2px}
.hsw-settings-placement,.hsw-settings-quick,.hsw-settings-delegation{display:flex;flex-direction:column;gap:8px;padding:10px 12px;border:1px solid var(--ui-stroke-tertiary);border-radius:9px;background:color-mix(in srgb,var(--ui-bg-secondary) 80%,var(--hsw-chip-bg-mix));min-width:0}
.hsw-settings-delegation-list{display:flex;flex-direction:column;gap:6px;min-width:0}
.hsw-settings-delegation-command{font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.66rem;padding:4px 7px;border-radius:6px;border:1px solid var(--ui-stroke-tertiary);background:color-mix(in srgb,var(--ui-bg-tertiary) 85%,var(--hsw-chip-bg-mix));color:var(--ui-text-secondary);overflow-wrap:anywhere}
.hsw-search-toggle-btn{display:inline-flex;align-items:center;justify-content:center;width:24px;height:24px;padding:0;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:color-mix(in srgb,var(--ui-bg-tertiary) 88%,var(--hsw-chip-bg-mix));color:var(--ui-text-secondary);font-size:.78rem;line-height:1;cursor:pointer;flex:none}
.hsw-search-toggle-btn:hover,.hsw-search-toggle-btn:focus-visible{background:var(--ui-row-hover-background);color:var(--ui-text-primary);border-color:var(--ui-stroke-secondary);outline:none}
.hsw-pill-ok{background:color-mix(in srgb,var(--hsw-good-fg) 16%,transparent);color:var(--hsw-good-fg);border:1px solid color-mix(in srgb,var(--hsw-good-fg) 36%,transparent)}
.hsw-ws-land-now{flex:none}
.hsw-outbox-comp,.hsw-outbox-reason{font-size:.64rem;color:var(--ui-text-tertiary);overflow-wrap:anywhere}
.hsw-flame-list{display:flex;flex-direction:column;gap:3px;min-width:0}
.hsw-flame-mode-toggle{display:inline-flex;align-items:center;gap:2px;padding:2px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:color-mix(in srgb,var(--ui-bg-tertiary) 82%,var(--hsw-chip-bg-mix))}
.hsw-flame-summary{font-size:.66rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.hsw-fork-btn{flex:none}
.hsw-cluster-zoom-btn{display:inline-flex;align-items:center;gap:4px;min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:6px;background:color-mix(in srgb,var(--ui-bg-tertiary) 85%,var(--hsw-chip-bg-mix));color:var(--ui-text-secondary);font-size:.64rem;font-weight:600;cursor:pointer}
.hsw-seq-ltr{direction:ltr;unicode-bidi:isolate}
.hsw-budget-summary{display:flex;align-items:center;flex-wrap:wrap;gap:6px 8px;padding:5px 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:color-mix(in srgb,var(--ui-bg-secondary) 82%,var(--hsw-chip-bg-mix));font-size:.66rem;min-width:0}
.hsw-budget-summary.is-unlimited{padding:2px 0;border:0;background:transparent}
.hsw-budget-summary.is-warn{border-color:color-mix(in srgb,var(--hsw-warn-fg) 42%,transparent);background:color-mix(in srgb,var(--hsw-warn-fg) 10%,var(--hsw-chip-bg-mix))}
.hsw-budget-reason{margin:2px 0;font-size:.68rem;color:var(--hsw-warn-fg);min-width:0;overflow-wrap:anywhere}
.hsw-budget-custom{display:flex;flex-wrap:wrap;align-items:flex-end;gap:8px;margin-top:8px;padding:8px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--hsw-sink-1);min-width:0}
.hsw-budget-field{display:flex;flex-direction:column;gap:3px;min-width:110px;flex:1 1 110px;font-size:.64rem;color:var(--ui-text-secondary)}
.hsw-budget-field input{min-height:26px;padding:2px 7px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg-base);color:var(--ui-text-primary);font-family:var(--dt-font-mono,monospace);font-size:.7rem;min-width:0}
.hsw-inline-err{font-size:.64rem;color:var(--hsw-bad-fg);overflow-wrap:anywhere;min-width:0}
.hsw-task-skip-btn{appearance:none;min-height:24px;padding:0 7px;border:1px solid var(--ui-stroke-tertiary);border-radius:5px;background:transparent;color:var(--ui-text-tertiary);font-size:.62rem;font-weight:600;cursor:pointer;flex:none}
.hsw-task-skip-btn:hover:not(:disabled){border-color:var(--ui-stroke-secondary);color:var(--ui-text-primary);background:var(--ui-row-hover-background)}
.hsw-task-skip-btn.is-confirm{border-color:color-mix(in srgb,var(--hsw-warn-fg) 52%,transparent);color:var(--hsw-warn-fg);background:color-mix(in srgb,var(--hsw-warn-fg) 12%,var(--hsw-chip-bg-mix))}
.hsw-cluster-zoom-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary)}
.hsw-mentions-stage{position:relative;width:100%;min-width:0;overflow:hidden}
.hsw-companion-pill{display:inline-flex;align-items:center;gap:7px;max-width:100%;height:26px;padding:0 10px;border:1px solid var(--ui-stroke-secondary);border-radius:999px;background:color-mix(in srgb,var(--ui-bg-elevated) 88%,var(--hsw-chip-bg-mix));color:var(--ui-text-secondary);font-size:.68rem}
.hsw-companion-cta{appearance:none;padding:2px 8px;border:0;border-radius:999px;background:color-mix(in srgb,var(--ui-accent) 18%,transparent);color:var(--ui-accent);font:inherit;font-size:.64rem;font-weight:650;cursor:pointer;white-space:nowrap}
.hsw-companion-cta:hover{background:color-mix(in srgb,var(--ui-accent) 28%,transparent)}
.hsw-tab-lead-icon{display:inline-flex;align-items:center;justify-content:center;flex:none}
.hsw-approval-detail,.hsw-band-dot,.hsw-band-m-tok,.hsw-brain-row,.hsw-chat-overlay-anchor,.hsw-copy-btn,.hsw-details-title,.hsw-diag-wrap,.hsw-explorer,.hsw-foot-cache,.hsw-room-composer-row,.hsw-room-input,.hsw-root--standby,.hsw-sidecar-root,.hsw-spark-svg,.hsw-studio-head,.hsw-thinking-caret,.hsw-thinking-text,.hsw-thinking-time{min-width:0}
.hsw-files-tier-bar{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:6px 10px 0;min-width:0}
.hsw-files-tier-btn{appearance:none;display:inline-flex;align-items:center;gap:5px;min-height:26px;padding:0 10px;border:1px solid var(--ui-stroke-tertiary);border-radius:999px;background:color-mix(in srgb,var(--ui-bg-tertiary) 86%,var(--hsw-chip-bg-mix));color:var(--ui-text-secondary);font:inherit;font-size:.69rem;font-weight:600;cursor:pointer;white-space:nowrap}
.hsw-files-tier-btn:hover{background:var(--ui-row-hover-background);color:var(--ui-text-primary);border-color:var(--ui-stroke-secondary)}
.hsw-files-tier-btn.is-on{background:color-mix(in srgb,var(--ui-accent) 18%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);border-color:color-mix(in srgb,var(--ui-accent) 52%,var(--ui-stroke-secondary))}
.hsw-files-internal-hint{font-size:.68rem;color:var(--ui-text-tertiary);padding:4px 2px;overflow-wrap:anywhere}
.hsw-files-verdicts{display:flex;flex-direction:column;gap:5px;min-width:0}
.hsw-files-verdict-row{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:5px 8px;border:1px solid var(--ui-stroke-tertiary);border-radius:7px;background:var(--hsw-sink-1);font-size:.7rem;min-width:0}
.hsw-shipped-card{display:flex;flex-direction:column;gap:8px;padding:10px 12px;border:1px solid var(--ui-stroke-secondary);border-radius:10px;background:var(--ui-bg-secondary);min-width:0}
.hsw-shipped-card.is-verified{border-color:color-mix(in srgb,var(--hsw-good-fg) 36%,var(--ui-stroke-secondary));background:color-mix(in srgb,var(--hsw-good-fg) 7%,var(--ui-bg-secondary))}
.hsw-shipped-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0}
.hsw-shipped-title{font-size:.78rem;font-weight:700;color:var(--ui-text-primary)}
.hsw-shipped-meta{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:.66rem;color:var(--ui-text-secondary);margin-inline-start:auto}
.hsw-shipped-summary{font-size:.74rem;line-height:1.45;color:var(--ui-text-primary);overflow-wrap:anywhere}
.hsw-shipped-proofs{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;min-width:0}
.hsw-shipped-run{display:flex;flex-direction:column;gap:4px;padding:7px 9px;border:1px solid var(--ui-stroke-tertiary);border-radius:8px;background:var(--hsw-sink-1);min-width:0}
.hsw-shipped-cmd{display:flex;align-items:center;justify-content:space-between;gap:8px;min-width:0;font-size:.7rem;color:var(--ui-text-primary);overflow-wrap:anywhere}
.hsw-shipped-copy{appearance:none;flex:none;min-height:24px;padding:0 8px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:color-mix(in srgb,var(--ui-bg-tertiary) 92%,var(--hsw-chip-bg-mix));color:var(--ui-text-primary);font:inherit;font-size:.64rem;font-weight:600;cursor:pointer}
.hsw-shipped-copy:hover{background:var(--ui-row-hover-background)}
.hsw-shipped-foot{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}
.hsw-bb-key{display:inline-flex;align-items:center;max-width:100%;padding:1px 6px;border:1px solid var(--ui-stroke-tertiary);border-radius:5px;background:var(--hsw-sink-2);color:var(--ui-text-primary);font-family:var(--dt-font-mono,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:.66rem;font-weight:600;overflow-wrap:anywhere}
.hsw-bb-val{font-size:.72rem;line-height:1.4;color:var(--ui-text-secondary);min-width:0;overflow-wrap:anywhere;flex:1 1 160px}
.hsw-bb-val.is-clamped{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.hsw-bb-more-btn{appearance:none;border:0;background:transparent;color:var(--ui-accent);font:inherit;font-size:.64rem;font-weight:600;padding:0 2px;cursor:pointer;flex:none}
.hsw-bb-more-btn:hover{text-decoration:underline}

/* ── Wave 3C: empty actions, member rows, settings tiers & inline errors ─── */
.hsw-empty-actions{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:8px;margin-top:8px;min-width:0}
.hsw-member-head-row{display:flex;align-items:center;flex-wrap:wrap;gap:3px 4px;width:100%;min-width:0}
.hsw-member-meta-row{display:flex;align-items:center;flex-wrap:wrap;gap:2px 5px;width:100%;min-width:0;font-size:.59rem;line-height:1.25;color:var(--ui-text-secondary)}
.hsw-settings-tier{border:1px solid var(--ui-stroke-tertiary);border-radius:9px;background:color-mix(in srgb,var(--ui-bg-secondary) 82%,var(--hsw-chip-bg-mix));min-width:0;overflow:hidden}
.hsw-settings-tier-summary{display:flex;align-items:center;gap:8px;min-height:32px;padding:6px 12px;font-size:.74rem;font-weight:650;color:var(--ui-text-primary);cursor:pointer;list-style:none;user-select:none}
.hsw-settings-tier-summary::-webkit-details-marker{display:none}
.hsw-settings-tier-summary:hover{background:var(--ui-row-hover-background)}
.hsw-settings-tier-summary:focus-visible{outline:2px solid var(--ui-accent);outline-offset:-2px}
.hsw-settings-tier-summary::after{content:'›';margin-inline-start:auto;color:var(--ui-text-quaternary);transition:transform .14s ease}
.hsw-settings-tier[open]>.hsw-settings-tier-summary::after{transform:rotate(90deg)}
[dir="rtl"] .hsw-settings-tier-summary::after{transform:scaleX(-1)}
[dir="rtl"] .hsw-settings-tier[open]>.hsw-settings-tier-summary::after{transform:scaleX(-1) rotate(90deg)}
.hsw-settings-reserved-badge{display:inline-flex;align-items:center;padding:1px 6px;border-radius:999px;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 42%,var(--ui-stroke-tertiary));background:color-mix(in srgb,var(--hsw-warn-fg) 10%,var(--ui-bg-secondary));color:var(--hsw-warn-fg);font-size:.6rem;font-weight:650;white-space:nowrap;flex:none}
.hsw-settings-confirm-bar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:8px 10px;border:1px solid color-mix(in srgb,var(--hsw-warn-fg) 45%,var(--ui-stroke-tertiary));border-radius:8px;background:color-mix(in srgb,var(--hsw-warn-fg) 10%,var(--ui-bg-secondary));color:var(--ui-text-primary);font-size:.7rem;line-height:1.35;min-width:0}
.hsw-inline-error{font-size:.68rem;line-height:1.35;color:var(--hsw-bad-fg);overflow-wrap:anywhere;min-width:0}

`

const STYLE_ID = 'hermes-swarm-surface'

function ensureStyle(onDispose) {
  if (typeof document === 'undefined') return
  if (document.getElementById(STYLE_ID)) return
  const el = document.createElement('style')
  el.id = STYLE_ID
  el.textContent = CSS
  document.head.appendChild(el)
  onDispose(() => el.remove())
}

