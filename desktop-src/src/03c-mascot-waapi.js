// ── Full 64x64 SVG Composition (React jsx/jsxs + Standalone HTML String) ────

function renderPathListJsx(jsx, paths, keyPrefix) {
  if (!paths || !paths.length) return null
  return paths.map((p, idx) => jsx('path', { d: p.d, fill: p.fill }, `${keyPrefix}${idx}`))
}

function resolvePersonaAndPalette(role, memberName, sessionId, palOverride) {
  const normRole = normalizeAvatarRole(role)
  const persona = getMemberPersona(normRole, memberName || '', sessionId || '')
  const pal = palOverride || getAvatarPalette(normRole, persona)
  return { normRole, persona, pal }
}

function normalizeAnimAndIdle(animState, idleVariant, seed) {
  const st = resolveAvatarAnimState({ activityKind: animState, state: animState })
  const iv = idleVariant || resolveIdleVariant(seed || 'hermes')
  return { st, iv }
}

export function createReactPixelMascot({ jsx, jsxs, memo }) {
  return memo(function PixelMascotGlyph({
    role = 'coder',
    memberName = '',
    sessionId = '',
    persona: personaOverride = null,
    svgRef = null,
    animState = 'standby',
    idleVariant = '',
    seed = '',
    size = 46,
    pal: palOverride = null
  }) {
    const resolved = personaOverride
      ? { normRole: personaOverride.role || normalizeAvatarRole(role), persona: personaOverride, pal: palOverride || getAvatarPalette(role, personaOverride) }
      : resolvePersonaAndPalette(role, memberName, sessionId, palOverride)
    const { normRole, persona, pal } = resolved
    const lod = size >= 120 ? 'studio' : size >= 36 ? 'card' : 'micro'
    const { st, iv } = normalizeAnimAndIdle(animState, idleVariant, seed || sessionId || memberName || normRole)
    const ch = buildCharacterLayers({ persona, pal, animState: st, idleVariant: iv })
    const ws = buildWorkstationLayers({ animState: st, idleVariant: iv, persona, pal })
    const isTyping = st === 'writing'
    const faceLightPaths = ch.faceLight && ch.faceLight.length ? [...ch.faceLight, ...ws.faceLight] : ws.faceLight

    const gWrap = (msName, pxName, paths, extraProps = null) => {
      const children = renderPathListJsx(jsx, paths, `${msName}-`)
      const props = { 'data-ms-layer': msName, ...(extraProps || {}), children }
      if (pxName) props['data-px-layer'] = pxName
      return jsx('g', props, msName)
    }

    return jsxs('svg', {
      ref: svgRef,
      viewBox: MASCOT_VIEWBOX,
      width: '100%',
      height: '100%',
      shapeRendering: 'crispEdges',
      className: 'hsw-avatar-svg',
      'data-ms-role': normRole,
      'data-ms-persona': persona.variantId || normRole,
      'data-ms-skin': persona.skinTone || 'porcelain',
      'data-ms-face': persona.faceStyle || 'bright_anime',
      'data-ms-hair': persona.hairstyle || 'twin_tails',
      'data-ms-wardrobe': persona.wardrobe || 'cyber_hoodie',
      'data-ms-acc': persona.accessory || 'code_clip',
      'data-ms-state': st,
      'data-ms-idle': st === 'standby' ? iv : undefined,
      'data-ms-lod': lod,
      'aria-hidden': 'true',
      children: [
        gWrap('backdrop', null, ws.backdrop),
        gWrap('desk-bg', 'desk-bg', ws.deskBg),
        gWrap('screen-content', null, ws.screenContent),
        gWrap('screen-anim', null, ws.screenAnim),
        jsxs(
          'g',
          {
            'data-ms-layer': 'body-rig',
            'data-px-layer': 'body-rig',
            style: { transformOrigin: '39px 48px' },
            children: [
              gWrap('hair-back', null, ch.hairBack, { style: { transformOrigin: '39px 20px' } }),
              gWrap('torso-wardrobe', null, ch.torso),
              jsxs(
                'g',
                {
                  'data-ms-layer': 'head-rig',
                  style: { transformOrigin: '39px 34px' },
                  children: [
                    gWrap('face-base', null, ch.headBase),
                    jsxs(
                      'g',
                      {
                        'data-ms-layer': 'eyes-rig',
                        children: [
                          jsxs(
                            'g',
                            {
                              'data-ms-layer': 'eyes-open',
                              style:
                                (ch.eyeMode
                                  ? ch.eyeMode === 'happy' || ch.eyeMode === 'squint' || ch.eyeMode === 'wide'
                                  : st === 'done' || st === 'reviewing' || st === 'blocked')
                                  ? { opacity: 0 }
                                  : undefined,
                              children: [
                                gWrap('eyes-sclera', null, ch.eyesOpen),
                                gWrap('iris-group', null, ch.iris, { style: { transformOrigin: '36px 25px' } })
                              ]
                            },
                            'eyes-open'
                          ),
                          gWrap('eyes-blink', 'pose-blink', ch.eyesBlink, { style: { opacity: 0 } }),
                          gWrap('eyes-happy', null, ch.eyesHappy, { style: { opacity: (ch.eyeMode ? ch.eyeMode === 'happy' : st === 'done') ? 1 : 0 } }),
                          gWrap('eyes-squint', null, ch.eyesSquint, { style: { opacity: (ch.eyeMode ? ch.eyeMode === 'squint' : st === 'reviewing') ? 1 : 0 } }),
                          gWrap('eyes-wide', null, ch.eyesWide, { style: { opacity: (ch.eyeMode ? ch.eyeMode === 'wide' : st === 'blocked') ? 1 : 0 } })
                        ]
                      },
                      'eyes-rig'
                    ),
                    gWrap('eyebrows', null, ch.brows),
                    gWrap('mouth', null, ch.mouth),
                    gWrap('hair-front', null, ch.hairFront),
                    gWrap('role-accessory', null, ch.accessory),
                    ws.headphonesOverlay.length ? gWrap('music-headphones', 'headphones-overlay', ws.headphonesOverlay) : null
                  ]
                },
                'head-rig'
              )
            ]
          },
          'body-rig'
        ),
        gWrap('screen-glow', 'screen-glow', ws.screenGlow),
        gWrap('face-light', 'face-light', faceLightPaths),
        gWrap('keyboard-fg', null, ws.keyboardFg),
        jsxs(
          'g',
          {
            'data-ms-layer': 'hands-rig',
            children: [
              gWrap('pose-a', 'pose-a', ws.poseA, { style: { opacity: isTyping ? 1 : 0 } }),
              gWrap('pose-b', 'pose-b', ws.poseB, { style: { opacity: 0 } }),
              gWrap('pose-action', null, ws.poseAction, { style: { opacity: isTyping ? 0 : 1 } })
            ]
          },
          'hands-rig'
        ),
        ws.keySparks.length ? gWrap('key-sparks', null, ws.keySparks) : null,
        jsxs(
          'g',
          {
            'data-ms-layer': 'fx-layer',
            children: [
              ws.fx.fxSparkle.length ? gWrap('fx-sparkle', 'fx-sparkle', ws.fx.fxSparkle, { style: { transformOrigin: '56px 10px' } }) : null,
              ws.fx.fxAlert.length ? gWrap('fx-alert', 'fx-alert', ws.fx.fxAlert, { style: { transformOrigin: '56px 10px' } }) : null,
              ws.fx.fxCheck.length ? gWrap('fx-check', 'fx-check', ws.fx.fxCheck, { style: { transformOrigin: '56px 9px' } }) : null,
              ws.fx.fxSteam.length ? gWrap('fx-steam', null, ws.fx.fxSteam, { style: { transformOrigin: '31px 36px' } }) : null,
              ws.fx.fxPackets.length ? gWrap('fx-packets', null, ws.fx.fxPackets, { style: { transformOrigin: '54px 9px' } }) : null,
              ws.fx.fxNotes.length ? gWrap('fx-notes', 'fx-music', ws.fx.fxNotes, { style: { transformOrigin: '56px 10px' } }) : null,
              ws.fx.fxRadar.length ? gWrap('fx-radar', null, ws.fx.fxRadar, { style: { transformOrigin: '56px 10px' } }) : null
            ]
          },
          'fx-layer'
        )
      ]
    })
  })
}

export const createReactMascotGlyph = ({ jsx, jsxs, memo }) => createReactPixelMascot({ jsx, jsxs, memo })

// ── GPU-Only Integer-Snapped WAAPI Choreography, Observers & RoleAvatar ─────

const safeAnimate = (el, keyframes, opts) => {
  if (!el || typeof el.animate !== 'function') return null
  try {
    return el.animate(keyframes, opts)
  } catch {
    return null
  }
}

export function attachPixelMascotWaapi(svg, { animState = 'writing', idleVariant = 'coffee', seed = '', size = 48, includeBlink = true } = {}) {
  if (!svg || typeof svg.querySelector !== 'function') return []
  const anims = []
  const push = a => {
    if (a) anims.push(a)
  }
  const loopAnim = (el, frames, duration, delay) => push(safeAnimate(el, frames, { duration, iterations: Infinity, delay }))
  const layer = name => svg.querySelector(`[data-ms-layer="${name}"]`)
  const body = layer('body-rig')
  const head = layer('head-rig')
  const hairBack = layer('hair-back')
  const eyesOpen = layer('eyes-open')
  const eyesBlink = layer('eyes-blink')
  const iris = layer('iris-group')
  const poseA = layer('pose-a')
  const poseB = layer('pose-b')
  const poseAction = layer('pose-action')
  const screenAnim = layer('screen-anim')
  const screenGlow = layer('screen-glow')
  const faceLight = layer('face-light')
  const keySparks = layer('key-sparks')
  const fxSparkle = layer('fx-sparkle')
  const fxAlert = layer('fx-alert')
  const fxCheck = layer('fx-check')
  const fxSteam = layer('fx-steam')
  const fxPackets = layer('fx-packets')
  const fxNotes = layer('fx-notes')
  const fxRadar = layer('fx-radar')

  const h = hashSeed(`${seed}:${animState}:${idleVariant}`)
  const allowMicro = size >= 24

  const addNaturalBlink = (periodMs = 4400) => {
    if (!includeBlink) return
    const d = -(h % periodMs)
    loopAnim(eyesOpen, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], periodMs, d)
    loopAnim(eyesBlink, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], periodMs, d)
  }

  if (animState === 'writing') {
    const dStep = -(h % 320)
    const dGroove = -(h % 640)
    // Snappy 2-frame alternating pixel typing hands!
    loopAnim(poseA, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.5, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], 320, dStep)
    loopAnim(poseB, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.5, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], 320, dStep)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'steps(1, end)' }, { transform: 'translate3d(0, 0.5px, 0)', offset: 0.25, easing: 'steps(1, end)' }, { transform: 'translate3d(0, 0, 0)', offset: 0.5, easing: 'steps(1, end)' }, { transform: 'translate3d(0, 0.5px, 0)', offset: 0.75, easing: 'steps(1, end)' }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 640, dGroove)
      loopAnim(hairBack, [{ transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' }, { transform: 'translate3d(0.4px, 0.6px, 0)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 640, dGroove - 90)
      loopAnim(iris, [{ transform: 'translate3d(-0.8px, 0, 0)', offset: 0, easing: 'steps(1, end)' }, { transform: 'translate3d(-0.8px, 0.6px, 0)', offset: 0.68, easing: 'steps(1, end)' }, { transform: 'translate3d(-0.8px, 0, 0)', offset: 1 }], 1920, -(h % 1920))
    }
    loopAnim(keySparks, [{ opacity: 0.95, transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'steps(1, end)' }, { opacity: 0.35, transform: 'translate3d(0, -1px, 0)', offset: 0.5, easing: 'steps(1, end)' }, { opacity: 0.95, transform: 'translate3d(0, 0, 0)', offset: 1 }], 320, dStep)
    loopAnim(screenAnim, [{ opacity: 1, transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'steps(1, end)' }, { opacity: 0.55, transform: 'translate3d(0, -2px, 0)', offset: 0.33, easing: 'steps(1, end)' }, { opacity: 1, transform: 'translate3d(0, -4px, 0)', offset: 0.66, easing: 'steps(1, end)' }, { opacity: 1, transform: 'translate3d(0, 0, 0)', offset: 1 }], 960, -(h % 960))
    loopAnim(screenGlow, [{ opacity: 0.78 }, { opacity: 1 }, { opacity: 0.82 }, { opacity: 0.98 }, { opacity: 0.78 }], 1120, -(h % 1120))
    addNaturalBlink(4800)
  } else if (animState === 'thinking') {
    const dT = -(h % 2200)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' }, { transform: 'translate3d(0.4px, -0.5px, 0)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 2200, dT)
      loopAnim(head, [{ transform: 'rotate(0deg)', offset: 0, easing: 'ease-in-out' }, { transform: 'rotate(3deg)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'rotate(0deg)', offset: 1 }], 2200, dT)
      loopAnim(iris, [{ transform: 'translate3d(0.4px, -0.18px, 0)', offset: 0, easing: 'ease-in-out' }, { transform: 'translate3d(0.75px, -0.25px, 0)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'translate3d(0.4px, -0.18px, 0)', offset: 1 }], 2200, dT)
    }
    loopAnim(fxSparkle, [{ opacity: 0.55, transform: 'translate3d(0, 0.5px, 0) rotate(0deg)', offset: 0 }, { opacity: 1, transform: 'translate3d(0, -1px, 0) rotate(180deg)', offset: 0.5 }, { opacity: 0.55, transform: 'translate3d(0, 0.5px, 0) rotate(360deg)', offset: 1 }], 4200, -(h % 4200))
    loopAnim(screenAnim, [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.45 }], 1800, -(h % 1800))
    addNaturalBlink(4200)
  } else if (animState === 'reading' || animState === 'searching') {
    const isSearch = animState === 'searching'
    const dur = isSearch ? 1300 : 1700
    const d = -(h % dur)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(-0.6px, 0.4px, 0)', offset: 0, easing: 'ease-in-out' }, { transform: 'translate3d(-1px, 0.7px, 0)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'translate3d(-0.6px, 0.4px, 0)', offset: 1 }], dur * 2, d)
      loopAnim(iris, isSearch
            ? [
                { transform: 'translate3d(-1.1px, -0.3px, 0)', offset: 0, easing: 'steps(1, end)' },
                { transform: 'translate3d(-0.2px, 0.3px, 0)', offset: 0.35, easing: 'steps(1, end)' },
                { transform: 'translate3d(-1.1px, 0.4px, 0)', offset: 0.7, easing: 'steps(1, end)' },
                { transform: 'translate3d(-1.1px, -0.3px, 0)', offset: 1 }
             ]
            : [
                { transform: 'translate3d(-1.1px, 0, 0)', offset: 0, easing: 'linear' },
                { transform: 'translate3d(-0.1px, 0, 0)', offset: 0.82, easing: 'steps(1, end)' },
                { transform: 'translate3d(-1.1px, 0, 0)', offset: 1 }
             ], dur, d)
    }
    loopAnim(screenAnim, isSearch
          ? [
              { transform: 'translate3d(-2px, -3px, 0)', opacity: 0.85 },
              { transform: 'translate3d(2px, 3px, 0)', opacity: 1 },
              { transform: 'translate3d(-2px, -3px, 0)', opacity: 0.85 }
           ]
          : [
              { transform: 'translate3d(0, -3px, 0)', opacity: 0.85 },
              { transform: 'translate3d(0, 9px, 0)', opacity: 0.95 },
              { transform: 'translate3d(0, -3px, 0)', opacity: 0.85 }
           ], dur * 1.4, d)
    if (fxRadar) {
      loopAnim(fxRadar, [{ opacity: 0.55, transform: 'translate3d(0, 0, 0)' }, { opacity: 1, transform: 'translate3d(-1px, -1px, 0)' }, { opacity: 0.55, transform: 'translate3d(0, 0, 0)' }], 1300, d)
    }
    addNaturalBlink(4500)
  } else if (animState === 'running') {
    const d = -(h % 1200)
    if (allowMicro) {
      loopAnim(head, [{ transform: 'translate3d(0, 0, 0)', offset: 0 }, { transform: 'translate3d(0, 0.8px, 0)', offset: 0.18 }, { transform: 'translate3d(0, 0, 0)', offset: 0.36 }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 1800, -(h % 1800))
    }
    loopAnim(screenAnim, [{ opacity: 0.65, transform: 'translate3d(0, 1px, 0)' }, { opacity: 1, transform: 'translate3d(0, 0, 0)' }, { opacity: 0.72, transform: 'translate3d(0, 0.5px, 0)' }, { opacity: 1, transform: 'translate3d(0, -0.5px, 0)' }, { opacity: 0.65, transform: 'translate3d(0, 1px, 0)' }], 1100, d)
    loopAnim(faceLight, [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }], 1100, d)
    addNaturalBlink(4600)
  } else if (animState === 'waiting_tool') {
    const dS = -(h % 2600)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' }, { transform: 'translate3d(0, -0.5px, 0)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 3200, -(h % 3200))
      loopAnim(poseAction, [{ transform: 'translate3d(0, 0, 0)', offset: 0 }, { transform: 'translate3d(0, -1.5px, 0)', offset: 0.42 }, { transform: 'translate3d(0, -1.5px, 0)', offset: 0.56 }, { transform: 'translate3d(0, 0, 0)', offset: 0.72 }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 5200, -(h % 5200))
    }
    loopAnim(fxSteam, [{ opacity: 0.2, transform: 'translate3d(0, 1.5px, 0)' }, { opacity: 0.92, transform: 'translate3d(0.5px, -0.5px, 0)' }, { opacity: 0.15, transform: 'translate3d(-0.5px, -2.5px, 0)' }], 2600, dS)
    loopAnim(screenAnim, [{ opacity: 0.4 }, { opacity: 1 }, { opacity: 0.4 }], 1800, dS)
    addNaturalBlink(3800)
  } else if (animState === 'coordinating') {
    const dP = -(h % 1500)
    if (allowMicro) {
      loopAnim(poseAction, [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -1px, 0)' }, { transform: 'translate3d(0, 0, 0)' }], 920, -(h % 920))
      loopAnim(head, [{ transform: 'rotate(-1deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1deg)' }], 1840, -(h % 1840))
    }
    loopAnim(fxPackets, [{ opacity: 0.2, transform: 'translate3d(-2px, 2px, 0)' }, { opacity: 1, transform: 'translate3d(0.5px, -0.5px, 0)' }, { opacity: 0, transform: 'translate3d(3px, -3px, 0)' }], 1500, dP)
    loopAnim(screenAnim, [{ opacity: 0.5 }, { opacity: 1 }, { opacity: 0.5 }], 1500, dP)
    addNaturalBlink(4200)
  } else if (animState === 'reviewing') {
    const dR = -(h % 2400)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(-0.5px, 0, 0)' }, { transform: 'translate3d(-0.9px, 0.5px, 0)' }, { transform: 'translate3d(-0.5px, 0, 0)' }], 2400, dR)
      loopAnim(poseAction, [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(-0.8px, -0.8px, 0)' }, { transform: 'translate3d(0, 0, 0)' }], 2400, dR)
    }
    loopAnim(screenAnim, [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.85 }, { opacity: 1 }, { opacity: 0.45 }], 2400, dR)
    loopAnim(fxCheck, [{ opacity: 0.35, transform: 'scale(0.88)' }, { opacity: 1, transform: 'scale(1.08)' }, { opacity: 0.35, transform: 'scale(0.88)' }], 2400, dR)
  } else if (animState === 'standby') {
    if (idleVariant === 'music') {
      // Cozy rhythmic music head-bob + floating ♪ notes!
      const dBeat = -(h % 1160)
      if (allowMicro) {
        loopAnim(head, [{ transform: 'translate3d(0, 0, 0) rotate(-2deg)', offset: 0, easing: 'ease-in-out' }, { transform: 'translate3d(0, 0.8px, 0) rotate(2deg)', offset: 0.5, easing: 'ease-in-out' }, { transform: 'translate3d(0, 0, 0) rotate(-2deg)', offset: 1 }], 1160, dBeat)
        loopAnim(hairBack, [{ transform: 'rotate(-1.5deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1.5deg)' }], 1160, dBeat - 90)
      }
      loopAnim(fxNotes, [{ opacity: 0.35, transform: 'translate3d(0, 1.5px, 0)' }, { opacity: 1, transform: 'translate3d(0.6px, -1px, 0)' }, { opacity: 0.35, transform: 'translate3d(-0.6px, -2.5px, 0)' }], 2320, dBeat)
      addNaturalBlink(4400)
    } else if (idleVariant === 'phone') {
      // Relaxed phone browsing: gentle breathing + subtle thumb scroll + warm pastel face-light pulse!
      const dPh = -(h % 2100)
      if (allowMicro) {
        loopAnim(body, [{ transform: 'translate3d(0.4px, 0, 0)' }, { transform: 'translate3d(0.4px, -0.5px, 0)' }, { transform: 'translate3d(0.4px, 0, 0)' }], 3600, -(h % 3600))
        loopAnim(iris, [{ transform: 'translate3d(-0.3px, 1px, 0)' }, { transform: 'translate3d(0.2px, 1px, 0)' }, { transform: 'translate3d(-0.3px, 1px, 0)' }], 2100, dPh)
        loopAnim(poseAction, [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -0.5px, 0)' }, { transform: 'translate3d(0, 0, 0)' }], 2100, dPh)
      }
      loopAnim(faceLight, [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }], 2100, dPh)
      addNaturalBlink(4200)
    } else {
      // Default Standby 'coffee': cozy breathing, periodic warm sip, curling steam wisps, peaceful blink!
      const dB = -(h % 3800)
      if (allowMicro) {
        loopAnim(body, [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -0.6px, 0)' }, { transform: 'translate3d(0, 0, 0)' }], 3800, dB)
        loopAnim(poseAction, [{ transform: 'translate3d(0, 0, 0)', offset: 0 }, { transform: 'translate3d(0, -1.6px, 0)', offset: 0.45 }, { transform: 'translate3d(0, -1.6px, 0)', offset: 0.58 }, { transform: 'translate3d(0, 0, 0)', offset: 0.74 }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 5600, -(h % 5600))
      }
      loopAnim(fxSteam, [{ opacity: 0.18, transform: 'translate3d(0, 1.5px, 0)' }, { opacity: 0.88, transform: 'translate3d(0.6px, -0.5px, 0)' }, { opacity: 0.14, transform: 'translate3d(-0.5px, -2.5px, 0)' }], 2800, -(h % 2800))
      addNaturalBlink(4800)
    }
    loopAnim(screenAnim, [{ opacity: 0.35 }, { opacity: 0.85 }, { opacity: 0.35 }], 3600, -(h % 3600))
  } else if (animState === 'done') {
    // Celebratory V-sign bounce + sparkling golden pixel stars!
    const dD = -(h % 2200)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -1px, 0)' }, { transform: 'translate3d(0, 0, 0)' }], 2200, dD)
      loopAnim(poseAction, [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -1.2px, 0)' }, { transform: 'translate3d(0, 0, 0)' }], 2200, dD)
    }
    loopAnim(fxCheck, [{ opacity: 0.55, transform: 'scale(0.92)' }, { opacity: 1, transform: 'scale(1.08)' }, { opacity: 0.55, transform: 'scale(0.92)' }], 2000, dD)
  } else if (animState === 'blocked') {
    const dA = -(h % 1400)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0, 0, 0)', offset: 0 }, { transform: 'translate3d(-0.8px, 0, 0)', offset: 0.06 }, { transform: 'translate3d(0.8px, 0, 0)', offset: 0.12 }, { transform: 'translate3d(0, 0, 0)', offset: 0.18 }, { transform: 'translate3d(0, 0, 0)', offset: 1 }], 2200, -(h % 2200))
    }
    loopAnim(fxAlert, [{ opacity: 0.55, transform: 'translate3d(0, 0, 0)' }, { opacity: 1, transform: 'translate3d(0, 0.8px, 0)' }, { opacity: 0.55, transform: 'translate3d(0, 0, 0)' }], 1400, dA)
    loopAnim(screenAnim, [{ opacity: 0.35 }, { opacity: 1 }, { opacity: 0.35 }], 1100, dA)
  }

  return anims
}

const isRetiredMember = m => {
  if (!m) return false
  if (m.group === 'retired') return true
  if (m.group === 'team') return false
  const st = String(m.state || '').toLowerCase()
  const status = String(m.status || '').toLowerCase()
  return st === 'retired' || status === 'departed' || st === 'closed'
}

const isDormantMember = m => {
  if (!m) return false
  const st = String(m.state || '').toLowerCase()
  const ds = String(m.display_state || '').toLowerCase()
  const status = String(m.status || '').toLowerCase()
  return st === 'dormant' || ds === 'dormant' || status === 'dormant'
}

const isSettledMember = m => {
  if (!m) return false
  if (isRetiredMember(m) || isDormantMember(m)) return true
  if (String(m.triage_tier || '').toLowerCase() === 'settled') return true
  const ds = String(m.display_state || '').toLowerCase()
  const st = String(m.state || '').toLowerCase()
  return ['done', 'completed', 'shipped'].includes(ds) || ['done', 'completed', 'shipped'].includes(st)
}

const splitGoalFallback = goalText => {
  const raw = String(goalText || '').trim()
  if (!raw) return { title: '', subtitle: '' }
  const firstBreak = raw.search(/[\n.?!]\s|:\s/)
  if (firstBreak > 12 && firstBreak < 100) {
    return {
      title: raw.slice(0, firstBreak).trim(),
      subtitle: raw.slice(firstBreak + 1).trim()
    }
  }
  if (raw.length <= 96) return { title: raw, subtitle: '' }
  const cut = raw.lastIndexOf(' ', 92)
  const idx = cut > 40 ? cut : 92
  return { title: `${raw.slice(0, idx).trim()}…`, subtitle: raw.slice(idx).trim() }
}

// ── shared animated 64x64 true crispEdges pixel-art Hermes mascots ──────────

const RoleAvatarGlyph = createReactPixelMascot({ jsx, jsxs, memo })

export function collectMascotWaapiAnims(svg, opts = {}) {
  return attachPixelMascotWaapi(svg, opts)
}

export function attachMascotWaapi(svg, opts = {}) {
  const anims = attachPixelMascotWaapi(svg, opts)
  return () => {
    for (const a of anims) {
      try {
        a.cancel()
      } catch {
        /* ignore */
      }
    }
  }
}

const _avTracked = new Map()
let _avIo = null
let _avVisBound = false

const cancelAnimList = anims => {
  if (!anims || !anims.length) return
  for (const a of anims) {
    try {
      a.cancel()
    } catch {
      /* ignore */
    }
  }
}

const syncAvPlayback = entry => {
  if (!entry) return
  const hidden = typeof document !== 'undefined' && Boolean(document.hidden)
  const shouldRun = !hidden && entry.visible !== false
  const apply = list => {
    if (!list || !list.length) return
    for (const a of list) {
      try {
        if (a.playState === 'finished') continue
        if (shouldRun && a.playState === 'paused') a.play()
        else if (!shouldRun && (a.playState === 'running' || a.playState === 'pending')) a.pause()
      } catch {
        /* ignore */
      }
    }
  }
  apply(entry.ambient)
  apply(entry.state)
}

const onAvVisibility = () => {
  for (const [wrap, entry] of [..._avTracked.entries()]) {
    if (wrap && wrap.isConnected === false) {
      cancelAnimList(entry.ambient)
      cancelAnimList(entry.state)
      if (_avIo) {
        try {
          _avIo.unobserve(wrap)
        } catch {
          /* ignore */
        }
      }
      _avTracked.delete(wrap)
      continue
    }
    syncAvPlayback(entry)
  }
  if (_avTracked.size === 0) disposeAvatarFx()
}

const ensureAvObservers = () => {
  if (typeof document !== 'undefined' && !_avVisBound) {
    document.addEventListener('visibilitychange', onAvVisibility)
    _avVisBound = true
  }
  if (typeof IntersectionObserver === 'function' && !_avIo) {
    _avIo = new IntersectionObserver(
      entries => {
        for (const ie of entries) {
          const rec = _avTracked.get(ie.target)
          if (!rec) continue
          rec.visible = Boolean(ie.isIntersecting)
          syncAvPlayback(rec)
        }
      },
      { rootMargin: '40px' }
    )
  }
}

const registerAvAnims = (wrap, slot, anims) => {
  if (!wrap || !anims || !anims.length) return
  ensureAvObservers()
  let rec = _avTracked.get(wrap)
  const isNew = !rec
  if (!rec) {
    rec = { ambient: [], state: [], visible: true }
    _avTracked.set(wrap, rec)
  }
  if (rec[slot] && rec[slot].length) {
    cancelAnimList(rec[slot])
  }
  rec[slot] = anims
  if (isNew && _avIo) {
    try {
      _avIo.observe(wrap)
    } catch {
      /* ignore */
    }
  }
  syncAvPlayback(rec)
}

const releaseAvAnims = (wrap, slot, anims) => {
  cancelAnimList(anims)
  if (!wrap) return
  const rec = _avTracked.get(wrap)
  if (!rec) return
  if (rec[slot] === anims) {
    rec[slot] = []
  }
  if (!rec.ambient.length && !rec.state.length) {
    if (_avIo) {
      try {
        _avIo.unobserve(wrap)
      } catch {
        /* ignore */
      }
    }
    _avTracked.delete(wrap)
    if (_avTracked.size === 0) disposeAvatarFx()
  }
}

const disposeAvatarFx = () => {
  for (const rec of _avTracked.values()) {
    cancelAnimList(rec.ambient)
    cancelAnimList(rec.state)
  }
  _avTracked.clear()
  if (_avIo) {
    try {
      _avIo.disconnect()
    } catch {
      /* ignore */
    }
    _avIo = null
  }
  if (_avVisBound && typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onAvVisibility)
    _avVisBound = false
  }
}

const MASCOT_DWELL_MS = 900

function useSettledAnimState(rawAnimState, motionPref = 'smooth', immediate = false) {
  const [settled, setSettled] = useState(rawAnimState)
  const lastSwitchRef = useRef(0)

  useEffect(() => {
    if (rawAnimState === settled) return undefined
    if (immediate || rawAnimState === 'done' || rawAnimState === 'blocked' || motionPref === 'off') {
      lastSwitchRef.current = Date.now()
      setSettled(rawAnimState)
      return undefined
    }
    const elapsed = lastSwitchRef.current ? Date.now() - lastSwitchRef.current : MASCOT_DWELL_MS
    const wait = Math.max(0, MASCOT_DWELL_MS - elapsed)
    if (wait === 0) {
      lastSwitchRef.current = Date.now()
      setSettled(rawAnimState)
      return undefined
    }
    const id = setTimeout(() => {
      lastSwitchRef.current = Date.now()
      setSettled(rawAnimState)
    }, wait)
    return () => clearTimeout(id)
  }, [rawAnimState, settled, motionPref, immediate])

  return immediate ? rawAnimState : settled
}

function useMascotAvatarWaapi(wrapRef, svgRef, auraRef, { animState, idleVariant, size = 64, animated = true, seed = '', mascotMotion = 'smooth' }) {
  const fxMode = useFxMode()
  const motionOff = fxMode === 'lite' || mascotMotion === 'off'
  const motionMinimal = mascotMotion === 'minimal'

  // Decoupled ambient blink + gentle breathing loop — NEVER cancelled/re-randomized on tool-state ticks!
  useEffect(() => {
    const wrap = wrapRef.current
    const svg = svgRef.current
    if (!wrap || !svg || !animated || motionOff || typeof window === 'undefined') {
      return undefined
    }
    const eyesOpen = svg.querySelector('[data-ms-layer="eyes-open"]')
    const eyesBlink = svg.querySelector('[data-ms-layer="eyes-blink"]')
    const body = svg.querySelector('[data-ms-layer="body-rig"]')
    const h = hashSeed(seed || 'ambient')
    const periodMs = 4200 + (h % 900)
    const d = -(h % periodMs)
    const ambientAnims = []
    const pushAmb = a => {
      if (a) ambientAnims.push(a)
    }
    pushAmb(
      safeAnimate(
        eyesOpen,
        [
          { opacity: 1, offset: 0, easing: 'steps(1, end)' },
          { opacity: 0, offset: 0.92, easing: 'steps(1, end)' },
          { opacity: 1, offset: 0.96, easing: 'steps(1, end)' },
          { opacity: 1, offset: 1 }
        ],
        { duration: periodMs, iterations: Infinity, delay: d }
      )
    )
    pushAmb(
      safeAnimate(
        eyesBlink,
        [
          { opacity: 0, offset: 0, easing: 'steps(1, end)' },
          { opacity: 1, offset: 0.92, easing: 'steps(1, end)' },
          { opacity: 0, offset: 0.96, easing: 'steps(1, end)' },
          { opacity: 0, offset: 1 }
        ],
        { duration: periodMs, iterations: Infinity, delay: d }
      )
    )
    if (motionMinimal && size >= 24) {
      pushAmb(
        safeAnimate(
          body,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' },
            { transform: 'translate3d(0, -0.4px, 0)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 3200, iterations: Infinity, delay: -(h % 3200) }
        )
      )
    }
    if (!ambientAnims.length) return undefined
    registerAvAnims(wrap, 'ambient', ambientAnims)
    return () => {
      releaseAvAnims(wrap, 'ambient', ambientAnims)
    }
  }, [animated, motionOff, motionMinimal, size, seed, wrapRef, svgRef])

  // State-specific action & aura choreography (blink decoupled so state switches stay butter-smooth!)
  useEffect(() => {
    const wrap = wrapRef.current
    const svg = svgRef.current
    const aura = auraRef.current
    if (!wrap || !svg || !animated || motionOff || typeof window === 'undefined') {
      return undefined
    }

    const anims = motionMinimal
      ? []
      : collectMascotWaapiAnims(svg, { animState, idleVariant, seed, size, includeBlink: false })
    const h = hashSeed(seed || animState)
    if (aura) {
      let auraAnim = null
      if (animState === 'writing' || animState === 'running' || animState === 'coordinating') {
        auraAnim = safeAnimate(
          aura,
          [
            { opacity: 0.44, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.78, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.44, offset: 1 }
          ],
          { duration: 1200, iterations: Infinity, delay: -(h % 1200) }
        )
      } else if (animState === 'thinking' || animState === 'reading' || animState === 'searching' || animState === 'reviewing') {
        auraAnim = safeAnimate(
          aura,
          [
            { opacity: 0.30, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.66, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.30, offset: 1 }
          ],
          { duration: 1850, iterations: Infinity, delay: -(h % 1850) }
        )
      } else if (animState === 'blocked') {
        auraAnim = safeAnimate(
          aura,
          [
            { opacity: 0.34, transform: 'scale(0.96)', offset: 0, easing: 'ease-in-out' },
            { opacity: 0.88, transform: 'scale(1.04)', offset: 0.48, easing: 'ease-in-out' },
            { opacity: 0.34, transform: 'scale(0.96)', offset: 1 }
          ],
          { duration: 1300, iterations: Infinity, delay: -(h % 1300) }
        )
      } else if (animState === 'standby' || animState === 'waiting_tool') {
        auraAnim = safeAnimate(
          aura,
          [
            { opacity: 0.14, offset: 0, easing: 'ease-in-out' },
            { opacity: 0.28, offset: 0.5, easing: 'ease-in-out' },
            { opacity: 0.14, offset: 1 }
          ],
          { duration: 3600, iterations: Infinity, delay: -(h % 3600) }
        )
      }
      if (auraAnim) anims.push(auraAnim)
    }

    if (!anims.length) return undefined
    registerAvAnims(wrap, 'state', anims)

    return () => {
      releaseAvAnims(wrap, 'state', anims)
    }
  }, [animState, idleVariant, size, animated, motionOff, motionMinimal, seed, wrapRef, svgRef, auraRef])
}

// ── Mascot Matrix LOD: LRU-Cached Static Pixel-Crisp SVG Data-URI Thumbnails ──

const _MICRO_URI_CACHE_CAP = 256
const _microUriCache = new Map()

const _microLruGet = key => {
  if (!_microUriCache.has(key)) return undefined
  const val = _microUriCache.get(key)
  _microUriCache.delete(key)
  _microUriCache.set(key, val)
  return val
}

const _microLruSet = (key, val) => {
  if (_microUriCache.has(key)) _microUriCache.delete(key)
  else if (_microUriCache.size >= _MICRO_URI_CACHE_CAP) {
    const oldest = _microUriCache.keys().next().value
    if (oldest !== undefined) _microUriCache.delete(oldest)
  }
  _microUriCache.set(key, val)
  return val
}

const _pathsToSvgStr = paths => {
  if (!paths || !paths.length) return ''
  let out = ''
  for (let i = 0; i < paths.length; i++) {
    const p = paths[i]
    if (!p || !p.d || !p.fill) continue
    out += `<path d="${p.d}" fill="${p.fill}"/>`
  }
  return out
}

export function getMascotMicroDataUri({
  role = 'coder',
  memberName = '',
  sessionId = '',
  persona: personaOverride = null,
  pal: palOverride = null,
  animState = 'standby',
  idleVariant = '',
  seed = ''
} = {}) {
  const resolved = personaOverride
    ? {
        normRole: personaOverride.role || normalizeAvatarRole(role),
        persona: personaOverride,
        pal: palOverride || getAvatarPalette(role, personaOverride)
      }
    : resolvePersonaAndPalette(role, memberName, sessionId, palOverride)
  const { normRole, persona, pal } = resolved
  const { st, iv } = normalizeAnimAndIdle(animState, idleVariant, seed || sessionId || memberName || normRole)
  const ivKey = st === 'standby' ? iv : '-'
  const cacheKey = [
    persona.variantId || normRole,
    persona.skinTone || '',
    persona.hairstyle || '',
    persona.hairRamp || '',
    persona.wardrobe || '',
    persona.accessory || '',
    persona.faceStyle || '',
    pal.outfit || '',
    pal.accent || '',
    pal.jewel || '',
    pal.eyeMid || '',
    st,
    ivKey
  ].join('\u0000')
  const cached = _microLruGet(cacheKey)
  if (cached) return cached

  const ch = buildCharacterLayers({ persona, pal, animState: st, idleVariant: iv })
  const ws = buildWorkstationLayers({ animState: st, idleVariant: iv, persona, pal })
  const eyesSvg =
    ch.eyeMode === 'happy'
      ? _pathsToSvgStr(ch.eyesHappy)
      : ch.eyeMode === 'squint'
        ? _pathsToSvgStr(ch.eyesSquint)
        : ch.eyeMode === 'wide'
          ? _pathsToSvgStr(ch.eyesWide)
          : _pathsToSvgStr(ch.eyesOpen) + _pathsToSvgStr(ch.iris)
  const handsSvg = st === 'writing' ? _pathsToSvgStr(ws.poseA) : _pathsToSvgStr(ws.poseAction)
  const fx = ws.fx || {}
  const body =
    _pathsToSvgStr(ws.backdrop) +
    _pathsToSvgStr(ws.deskBg) +
    _pathsToSvgStr(ws.screenContent) +
    _pathsToSvgStr(ws.screenAnim) +
    _pathsToSvgStr(ch.hairBack) +
    _pathsToSvgStr(ch.torso) +
    _pathsToSvgStr(ch.headBase) +
    eyesSvg +
    _pathsToSvgStr(ch.brows) +
    _pathsToSvgStr(ch.mouth) +
    _pathsToSvgStr(ch.hairFront) +
    _pathsToSvgStr(ch.accessory) +
    _pathsToSvgStr(ws.headphonesOverlay) +
    _pathsToSvgStr(ws.screenGlow) +
    _pathsToSvgStr(ch.faceLight) +
    _pathsToSvgStr(ws.faceLight) +
    _pathsToSvgStr(ws.keyboardFg) +
    handsSvg +
    _pathsToSvgStr(ws.keySparks) +
    _pathsToSvgStr(fx.fxSparkle) +
    _pathsToSvgStr(fx.fxAlert) +
    _pathsToSvgStr(fx.fxCheck) +
    _pathsToSvgStr(fx.fxSteam) +
    _pathsToSvgStr(fx.fxPackets) +
    _pathsToSvgStr(fx.fxNotes) +
    _pathsToSvgStr(fx.fxRadar)
  const svgStr = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${MASCOT_VIEWBOX}" shape-rendering="crispEdges">${body}</svg>`
  const uri = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgStr)}`
  return _microLruSet(cacheKey, uri)
}

export const RoleAvatar = memo(function RoleAvatar({
  role = 'coder',
  memberName = '',
  size = 32,
  retired = false,
  state = '',
  phase = '',
  activityKind = '',
  idleVariant = '',
  seed = '',
  animated,
  immediate = false,
  staticThumb = false,
  className = '',
  inspectData = null,
  onInspect = null,
  inspectLabel = ''
}) {
  const { mountId, mascotMotion } = useContext(PaneContext)
  const norm = normalizeAvatarRole(role)
  const resolvedMemberName = memberName || (inspectData && inspectData.name) || ''
  const persona = getMemberPersona(norm, resolvedMemberName, seed)
  const pal = getAvatarPalette(norm, persona)
  const rawAnimState = resolveAvatarAnimState({ state, phase, activityKind, retired })
  const animState = useSettledAnimState(rawAnimState, mascotMotion, immediate)
  const resolvedSeed = seed || resolvedMemberName || `${norm}:${size}`
  const resolvedIdle = resolveIdleVariant(resolvedSeed, norm, idleVariant)
  const fxMode = useFxMode()
  const useStaticThumb = Boolean(staticThumb) && size <= 32
  const isAnimated = animated !== undefined ? Boolean(animated) : true
  const isLive = !useStaticThumb && isAnimated && fxMode !== 'lite' && mascotMotion !== 'off' && !retired
  const wrapRef = useRef(null)
  const svgRef = useRef(null)
  const auraRef = useRef(null)
  const interactive = Boolean(onInspect || inspectData)

  useMascotAvatarWaapi(wrapRef, svgRef, auraRef, {
    animState,
    idleVariant: resolvedIdle,
    size,
    animated: isAnimated && !useStaticThumb,
    seed: resolvedSeed,
    mascotMotion
  })

  const thumbUri = useStaticThumb
    ? getMascotMicroDataUri({
        role: norm,
        memberName: resolvedMemberName,
        sessionId: seed,
        persona,
        pal,
        animState,
        idleVariant: resolvedIdle,
        seed: resolvedSeed
      })
    : ''

  const triggerInspect = e => {
    if (!interactive) return
    e.stopPropagation()
    if (typeof onInspect === 'function') {
      onInspect()
    } else if (inspectData) {
      openMascotInspector(
        {
          ...inspectData,
          name: inspectData.name || resolvedMemberName,
          role: norm,
          seed: resolvedSeed,
          idleVariant: resolvedIdle,
          animState
        },
        mountId
      )
    }
  }

  return (useStaticThumb ? jsx : jsxs)('span', {
    ref: wrapRef,
    role: interactive ? 'button' : undefined,
    tabIndex: interactive ? 0 : undefined,
    className: cn('hsw-avatar', `is-${norm}`, retired && 'is-retired', interactive && 'is-inspectable', className),
    'data-av-role': norm,
    'data-av-persona': persona.variantId || 'canonical',
    'data-av-state': animState,
    'data-av-idle': animState === 'standby' ? resolvedIdle : undefined,
    'data-av-live': isLive ? '1' : '0',
    'data-av-thumb': useStaticThumb ? '1' : undefined,
    title: interactive ? inspectLabel || undefined : undefined,
    'aria-label': interactive ? inspectLabel || `Inspect ${norm} mascot` : undefined,
    'aria-hidden': interactive ? undefined : 'true',
    onClick: interactive ? triggerInspect : undefined,
    onKeyDown: interactive
      ? e => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            triggerInspect(e)
          }
        }
      : undefined,
    style: {
      width: `${size}px`,
      height: `${size}px`,
      minWidth: `${size}px`,
      color: pal.fg,
      backgroundColor: pal.bg,
      borderColor: animState === 'blocked' ? undefined : pal.bd
    },
    children: useStaticThumb
      ? jsx('img', {
          className: 'hsw-av-thumb',
          src: thumbUri,
          width: size,
          height: size,
          alt: '',
          'aria-hidden': 'true',
          draggable: false,
          decoding: 'async',
          style: {
            display: 'block',
            width: '100%',
            height: '100%',
            objectFit: 'contain',
            imageRendering: 'pixelated',
            pointerEvents: 'none',
            userSelect: 'none'
          }
        }, 'thumb')
      : [
          jsx('span', { ref: auraRef, className: 'hsw-av-aura' }, 'aura'),
          jsx(
            RoleAvatarGlyph,
            {
              role: norm,
              memberName: resolvedMemberName,
              sessionId: seed,
              persona,
              svgRef,
              animState,
              idleVariant: resolvedIdle,
              seed: resolvedSeed,
              size,
              pal
            },
            'glyph'
          )
        ]
  })
})
