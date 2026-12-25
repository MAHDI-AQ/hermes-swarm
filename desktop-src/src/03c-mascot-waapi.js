// ── 64x64 CrispEdges SVG Mascot & GPU-Only WAAPI Choreography ───────────────

const renderPathListJsx = (paths, keyPrefix) => {
  if (!paths || !paths.length) return null
  return paths.map((p, idx) => jsx('path', { d: p.d, fill: p.fill }, `${keyPrefix}${idx}`))
}

const resolvePersonaAndPalette = (role, memberName, sessionId, palOverride) => {
  const normRole = normalizeAvatarRole(role, '', memberName)
  const persona = getMemberPersona(normRole, memberName || '', sessionId || '')
  const pal = palOverride || getAvatarPalette(normRole, persona)
  return { normRole, persona, pal }
}

const PixelMascotGlyph = memo(function PixelMascotGlyph({
  role = 'coder',
  memberName = '',
  sessionId = '',
  persona: personaOverride = null,
  svgRef = null,
  animState = 'standby',
  reaction = '',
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
  const rx = resolveMascotReaction({ reaction, state: animState, activityKind: animState })
  const st = resolveAvatarAnimState({ activityKind: animState, state: animState, role: normRole, reaction: rx })
  const iv = resolveIdleVariant(seed || sessionId || memberName || normRole, normRole, idleVariant)
  const ch = buildCharacterLayers({ persona, pal, animState: st, idleVariant: iv })
  const ws = buildWorkstationLayers({ animState: st, idleVariant: iv, persona, pal, reaction: rx })
  const isTyping = st === 'writing'
  const faceLightPaths = ch.faceLight && ch.faceLight.length ? [...ch.faceLight, ...ws.faceLight] : ws.faceLight

  const gWrap = (msName, paths, extraProps = null) =>
    jsx('g', { 'data-ms-layer': msName, ...(extraProps || {}), children: renderPathListJsx(paths, `${msName}-`) }, msName)

  const openHidden = ch.eyeMode === 'happy' || ch.eyeMode === 'squint' || ch.eyeMode === 'wide'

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
    'data-ms-reaction': rx || undefined,
    'data-ms-idle': st === 'standby' ? iv : undefined,
    'data-ms-lod': lod,
    'aria-hidden': 'true',
    children: [
      gWrap('backdrop', ws.backdrop),
      gWrap('desk-bg', ws.deskBg),
      gWrap('screen-content', ws.screenContent),
      gWrap('screen-anim', ws.screenAnim),
      jsxs(
        'g',
        {
          'data-ms-layer': 'body-rig',
          style: { transformOrigin: '39px 48px' },
          children: [
            gWrap('hair-back', ch.hairBack, { style: { transformOrigin: '39px 20px' } }),
            gWrap('torso-wardrobe', ch.torso),
            jsxs(
              'g',
              {
                'data-ms-layer': 'head-rig',
                style: { transformOrigin: '39px 34px' },
                children: [
                  gWrap('face-base', ch.headBase),
                  jsxs(
                    'g',
                    {
                      'data-ms-layer': 'eyes-rig',
                      children: [
                        jsxs(
                          'g',
                          {
                            'data-ms-layer': 'eyes-open',
                            style: openHidden ? { opacity: 0 } : undefined,
                            children: [
                              gWrap('eyes-sclera', ch.eyesOpen),
                              gWrap('iris-group', ch.iris, { style: { transformOrigin: '36px 25px' } })
                            ]
                          },
                          'eyes-open'
                        ),
                        gWrap('eyes-blink', ch.eyesBlink, { style: { opacity: 0 } }),
                        gWrap('eyes-happy', ch.eyesHappy, { style: { opacity: ch.eyeMode === 'happy' ? 1 : 0 } }),
                        gWrap('eyes-squint', ch.eyesSquint, { style: { opacity: ch.eyeMode === 'squint' ? 1 : 0 } }),
                        gWrap('eyes-wide', ch.eyesWide, { style: { opacity: ch.eyeMode === 'wide' ? 1 : 0 } })
                      ]
                    },
                    'eyes-rig'
                  ),
                  gWrap('eyebrows', ch.brows),
                  gWrap('mouth', ch.mouth),
                  gWrap('hair-front', ch.hairFront),
                  gWrap('role-accessory', ch.accessory),
                  ws.headphonesOverlay.length ? gWrap('music-headphones', ws.headphonesOverlay) : null
                ]
              },
              'head-rig'
            )
          ]
        },
        'body-rig'
      ),
      gWrap('screen-glow', ws.screenGlow),
      gWrap('face-light', faceLightPaths),
      gWrap('keyboard-fg', ws.keyboardFg),
      jsxs(
        'g',
        {
          'data-ms-layer': 'hands-rig',
          children: [
            gWrap('pose-a', ws.poseA, { style: { opacity: isTyping ? 1 : 0 } }),
            gWrap('pose-b', ws.poseB, { style: { opacity: 0 } }),
            gWrap('pose-action', ws.poseAction, { style: { opacity: isTyping ? 0 : 1 } })
          ]
        },
        'hands-rig'
      ),
      ws.keySparks.length ? gWrap('key-sparks', ws.keySparks) : null,
      jsxs(
        'g',
        {
          'data-ms-layer': 'fx-layer',
          children: [
            ws.fx.fxSparkle.length ? gWrap('fx-sparkle', ws.fx.fxSparkle, { style: { transformOrigin: '56px 10px' } }) : null,
            ws.fx.fxAlert.length ? gWrap('fx-alert', ws.fx.fxAlert, { style: { transformOrigin: '56px 10px' } }) : null,
            ws.fx.fxCheck.length ? gWrap('fx-check', ws.fx.fxCheck, { style: { transformOrigin: '56px 9px' } }) : null,
            ws.fx.fxSteam.length ? gWrap('fx-steam', ws.fx.fxSteam, { style: { transformOrigin: '31px 36px' } }) : null,
            ws.fx.fxPackets.length ? gWrap('fx-packets', ws.fx.fxPackets, { style: { transformOrigin: '54px 9px' } }) : null,
            ws.fx.fxNotes.length ? gWrap('fx-notes', ws.fx.fxNotes, { style: { transformOrigin: '56px 10px' } }) : null,
            ws.fx.fxRadar.length ? gWrap('fx-radar', ws.fx.fxRadar, { style: { transformOrigin: '56px 10px' } }) : null
          ]
        },
        'fx-layer'
      )
    ]
  })
})

// ── GPU-Only WAAPI Choreography (transform & opacity ONLY, document.hidden + reduced-motion guarded) ──

const safeAnimate = (el, keyframes, opts) => {
  if (!el || typeof el.animate !== 'function' || prefersReducedMotion()) return null
  try {
    return el.animate(keyframes, opts)
  } catch {
    return null
  }
}

const attachPixelMascotWaapi = (svg, { animState = 'writing', idleVariant = 'coffee', seed = '', size = 48, includeBlink = true } = {}) => {
  if (!svg || typeof svg.querySelector !== 'function' || prefersReducedMotion()) return []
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

  const hs = hashSeed(`${seed}:${animState}:${idleVariant}`)
  const allowMicro = size >= 24

  const addBlink = (periodMs = 4400) => {
    if (!includeBlink) return
    const d = -(hs % periodMs)
    loopAnim(eyesOpen, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], periodMs, d)
    loopAnim(eyesBlink, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], periodMs, d)
  }

  if (animState === 'writing') {
    const dStep = -(hs % 320)
    const dGroove = -(hs % 640)
    loopAnim(poseA, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.5, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], 320, dStep)
    loopAnim(poseB, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.5, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], 320, dStep)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0,0,0)', offset: 0, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0.5px,0)', offset: 0.25, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0,0)', offset: 0.5, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0.5px,0)', offset: 0.75, easing: 'steps(1, end)' }, { transform: 'translate3d(0,0,0)', offset: 1 }], 640, dGroove)
      loopAnim(hairBack, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0.4px,0.6px,0)' }, { transform: 'translate3d(0,0,0)' }], 640, dGroove - 90)
      loopAnim(iris, [{ transform: 'translate3d(-0.8px,0,0)', offset: 0, easing: 'steps(1, end)' }, { transform: 'translate3d(-0.8px,0.6px,0)', offset: 0.68, easing: 'steps(1, end)' }, { transform: 'translate3d(-0.8px,0,0)', offset: 1 }], 1920, -(hs % 1920))
    }
    loopAnim(keySparks, [{ opacity: 0.95, transform: 'translate3d(0,0,0)', offset: 0, easing: 'steps(1, end)' }, { opacity: 0.35, transform: 'translate3d(0,-1px,0)', offset: 0.5, easing: 'steps(1, end)' }, { opacity: 0.95, transform: 'translate3d(0,0,0)', offset: 1 }], 320, dStep)
    loopAnim(screenAnim, [{ opacity: 1, transform: 'translate3d(0,0,0)', offset: 0, easing: 'steps(1, end)' }, { opacity: 0.55, transform: 'translate3d(0,-2px,0)', offset: 0.33, easing: 'steps(1, end)' }, { opacity: 1, transform: 'translate3d(0,-4px,0)', offset: 0.66, easing: 'steps(1, end)' }, { opacity: 1, transform: 'translate3d(0,0,0)', offset: 1 }], 960, -(hs % 960))
    loopAnim(screenGlow, [{ opacity: 0.78 }, { opacity: 1 }, { opacity: 0.82 }, { opacity: 0.98 }, { opacity: 0.78 }], 1120, -(hs % 1120))
    addBlink(4800)
  } else if (animState === 'thinking') {
    const dT = -(hs % 2200)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0.4px,-0.5px,0)' }, { transform: 'translate3d(0,0,0)' }], 2200, dT)
      loopAnim(head, [{ transform: 'rotate(0deg)' }, { transform: 'rotate(3deg)' }, { transform: 'rotate(0deg)' }], 2200, dT)
      loopAnim(iris, [{ transform: 'translate3d(0.4px,-0.18px,0)' }, { transform: 'translate3d(0.75px,-0.25px,0)' }, { transform: 'translate3d(0.4px,-0.18px,0)' }], 2200, dT)
    }
    loopAnim(fxSparkle, [{ opacity: 0.55, transform: 'translate3d(0,0.5px,0) rotate(0deg)' }, { opacity: 1, transform: 'translate3d(0,-1px,0) rotate(180deg)' }, { opacity: 0.55, transform: 'translate3d(0,0.5px,0) rotate(360deg)' }], 4200, -(hs % 4200))
    loopAnim(screenAnim, [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.45 }], 1800, -(hs % 1800))
    addBlink(4200)
  } else if (animState === 'reading' || animState === 'searching') {
    const isSearch = animState === 'searching'
    const dur = isSearch ? 1300 : 1700
    const d = -(hs % dur)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(-0.6px,0.4px,0)' }, { transform: 'translate3d(-1px,0.7px,0)' }, { transform: 'translate3d(-0.6px,0.4px,0)' }], dur * 2, d)
      loopAnim(iris, isSearch ? [{ transform: 'translate3d(-1.1px,-0.3px,0)' }, { transform: 'translate3d(-0.2px,0.3px,0)' }, { transform: 'translate3d(-1.1px,0.4px,0)' }, { transform: 'translate3d(-1.1px,-0.3px,0)' }] : [{ transform: 'translate3d(-1.1px,0,0)' }, { transform: 'translate3d(-0.1px,0,0)' }, { transform: 'translate3d(-1.1px,0,0)' }], dur, d)
    }
    loopAnim(screenAnim, isSearch ? [{ transform: 'translate3d(-2px,-3px,0)', opacity: 0.85 }, { transform: 'translate3d(2px,3px,0)', opacity: 1 }, { transform: 'translate3d(-2px,-3px,0)', opacity: 0.85 }] : [{ transform: 'translate3d(0,-3px,0)', opacity: 0.85 }, { transform: 'translate3d(0,9px,0)', opacity: 0.95 }, { transform: 'translate3d(0,-3px,0)', opacity: 0.85 }], dur * 1.4, d)
    if (fxRadar) loopAnim(fxRadar, [{ opacity: 0.55, transform: 'translate3d(0,0,0)' }, { opacity: 1, transform: 'translate3d(-1px,-1px,0)' }, { opacity: 0.55, transform: 'translate3d(0,0,0)' }], 1300, d)
    addBlink(4500)
  } else if (animState === 'running') {
    const d = -(hs % 1200)
    if (allowMicro) loopAnim(head, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,0.8px,0)', offset: 0.18 }, { transform: 'translate3d(0,0,0)', offset: 0.36 }, { transform: 'translate3d(0,0,0)' }], 1800, -(hs % 1800))
    loopAnim(screenAnim, [{ opacity: 0.65, transform: 'translate3d(0,1px,0)' }, { opacity: 1, transform: 'translate3d(0,0,0)' }, { opacity: 0.72, transform: 'translate3d(0,0.5px,0)' }, { opacity: 1, transform: 'translate3d(0,-0.5px,0)' }, { opacity: 0.65, transform: 'translate3d(0,1px,0)' }], 1100, d)
    loopAnim(faceLight, [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }], 1100, d)
    addBlink(4600)
  } else if (animState === 'waiting_tool') {
    const dS = -(hs % 2600)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-0.5px,0)' }, { transform: 'translate3d(0,0,0)' }], 3200, -(hs % 3200))
      loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1.5px,0)', offset: 0.45 }, { transform: 'translate3d(0,-1.5px,0)', offset: 0.58 }, { transform: 'translate3d(0,0,0)', offset: 0.75 }, { transform: 'translate3d(0,0,0)' }], 5200, -(hs % 5200))
    }
    loopAnim(fxSteam, [{ opacity: 0.2, transform: 'translate3d(0,1.5px,0)' }, { opacity: 0.92, transform: 'translate3d(0.5px,-0.5px,0)' }, { opacity: 0.15, transform: 'translate3d(-0.5px,-2.5px,0)' }], 2600, dS)
    loopAnim(screenAnim, [{ opacity: 0.4 }, { opacity: 1 }, { opacity: 0.4 }], 1800, dS)
    addBlink(3800)
  } else if (animState === 'coordinating') {
    const dP = -(hs % 1500)
    if (allowMicro) {
      loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1px,0)' }, { transform: 'translate3d(0,0,0)' }], 920, -(hs % 920))
      loopAnim(head, [{ transform: 'rotate(-1deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1deg)' }], 1840, -(hs % 1840))
    }
    loopAnim(fxPackets, [{ opacity: 0.2, transform: 'translate3d(-2px,2px,0)' }, { opacity: 1, transform: 'translate3d(0.5px,-0.5px,0)' }, { opacity: 0, transform: 'translate3d(3px,-3px,0)' }], 1500, dP)
    loopAnim(screenAnim, [{ opacity: 0.5 }, { opacity: 1 }, { opacity: 0.5 }], 1500, dP)
    addBlink(4200)
  } else if (animState === 'reviewing') {
    const dR = -(hs % 2400)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(-0.5px,0,0)' }, { transform: 'translate3d(-0.9px,0.5px,0)' }, { transform: 'translate3d(-0.5px,0,0)' }], 2400, dR)
      loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(-0.8px,-0.8px,0)' }, { transform: 'translate3d(0,0,0)' }], 2400, dR)
    }
    loopAnim(screenAnim, [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.85 }, { opacity: 1 }, { opacity: 0.45 }], 2400, dR)
    loopAnim(fxCheck, [{ opacity: 0.35, transform: 'scale(0.88)' }, { opacity: 1, transform: 'scale(1.08)' }, { opacity: 0.35, transform: 'scale(0.88)' }], 2400, dR)
  } else if (animState === 'standby') {
    if (idleVariant === 'music') {
      const dBeat = -(hs % 1160)
      if (allowMicro) {
        loopAnim(head, [{ transform: 'translate3d(0,0,0) rotate(-2deg)' }, { transform: 'translate3d(0,0.8px,0) rotate(2deg)' }, { transform: 'translate3d(0,0,0) rotate(-2deg)' }], 1160, dBeat)
        loopAnim(hairBack, [{ transform: 'rotate(-1.5deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1.5deg)' }], 1160, dBeat - 90)
      }
      loopAnim(fxNotes, [{ opacity: 0.35, transform: 'translate3d(0,1.5px,0)' }, { opacity: 1, transform: 'translate3d(0.6px,-1px,0)' }, { opacity: 0.35, transform: 'translate3d(-0.6px,-2.5px,0)' }], 2320, dBeat)
      addBlink(4400)
    } else if (idleVariant === 'phone') {
      const dPh = -(hs % 2100)
      if (allowMicro) {
        loopAnim(body, [{ transform: 'translate3d(0.4px,0,0)' }, { transform: 'translate3d(0.4px,-0.5px,0)' }, { transform: 'translate3d(0.4px,0,0)' }], 3600, -(hs % 3600))
        loopAnim(iris, [{ transform: 'translate3d(-0.3px,1px,0)' }, { transform: 'translate3d(0.2px,1px,0)' }, { transform: 'translate3d(-0.3px,1px,0)' }], 2100, dPh)
        loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-0.5px,0)' }, { transform: 'translate3d(0,0,0)' }], 2100, dPh)
      }
      loopAnim(faceLight, [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }], 2100, dPh)
      addBlink(4200)
    } else {
      const dB = -(hs % 3800)
      if (allowMicro) {
        loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-0.6px,0)' }, { transform: 'translate3d(0,0,0)' }], 3800, dB)
        loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1.6px,0)', offset: 0.45 }, { transform: 'translate3d(0,-1.6px,0)', offset: 0.58 }, { transform: 'translate3d(0,0,0)', offset: 0.74 }, { transform: 'translate3d(0,0,0)' }], 5600, -(hs % 5600))
      }
      loopAnim(fxSteam, [{ opacity: 0.18, transform: 'translate3d(0,1.5px,0)' }, { opacity: 0.88, transform: 'translate3d(0.6px,-0.5px,0)' }, { opacity: 0.14, transform: 'translate3d(-0.5px,-2.5px,0)' }], 2800, -(hs % 2800))
      addBlink(4800)
    }
    loopAnim(screenAnim, [{ opacity: 0.35 }, { opacity: 0.85 }, { opacity: 0.35 }], 3600, -(hs % 3600))
  } else if (animState === 'done' || animState === 'celebrating') {
    const dur = animState === 'celebrating' ? 1400 : 2200
    const dD = -(hs % dur)
    if (allowMicro) {
      loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: `translate3d(0,${animState === 'celebrating' ? '-1.6px' : '-1px'},0)` }, { transform: 'translate3d(0,0,0)' }], dur, dD)
      loopAnim(poseAction, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(0,-1.6px,0)' }, { transform: 'translate3d(0,0,0)' }], dur, dD)
    }
    loopAnim(fxCheck, [{ opacity: 0.55, transform: 'scale(0.9)' }, { opacity: 1, transform: 'scale(1.12)' }, { opacity: 0.55, transform: 'scale(0.9)' }], dur, dD)
    if (fxSparkle) loopAnim(fxSparkle, [{ opacity: 0.35, transform: 'translate3d(0,1px,0) scale(0.85)' }, { opacity: 1, transform: 'translate3d(0,-1.5px,0) scale(1.15)' }, { opacity: 0.35, transform: 'translate3d(0,1px,0) scale(0.85)' }], 1100, dD)
  } else if (animState === 'blocked') {
    const dA = -(hs % 1400)
    if (allowMicro) loopAnim(body, [{ transform: 'translate3d(0,0,0)' }, { transform: 'translate3d(-0.8px,0,0)', offset: 0.06 }, { transform: 'translate3d(0.8px,0,0)', offset: 0.12 }, { transform: 'translate3d(0,0,0)', offset: 0.18 }, { transform: 'translate3d(0,0,0)' }], 2200, -(hs % 2200))
    loopAnim(fxAlert, [{ opacity: 0.55, transform: 'translate3d(0,0,0)' }, { opacity: 1, transform: 'translate3d(0,0.8px,0)' }, { opacity: 0.55, transform: 'translate3d(0,0,0)' }], 1400, dA)
    loopAnim(screenAnim, [{ opacity: 0.35 }, { opacity: 1 }, { opacity: 0.35 }], 1100, dA)
  }
  return anims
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
  const shouldRun = !hidden && !prefersReducedMotion() && entry.visible !== false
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

function onAvVisibility() {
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
  if (rec[slot] && rec[slot].length) cancelAnimList(rec[slot])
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
  if (rec[slot] === anims) rec[slot] = []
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

const useMascotAvatarWaapi = (wrapRef, svgRef, auraRef, { animState, idleVariant, size = 48, animated = true, seed = '', reducedMotion = false }) => {
  const motionOff = !animated || reducedMotion || prefersReducedMotion()

  useEffect(() => {
    const wrap = wrapRef.current
    const svg = svgRef.current
    if (!wrap || !svg || motionOff || typeof window === 'undefined') return undefined
    const eyesOpen = svg.querySelector('[data-ms-layer="eyes-open"]')
    const eyesBlink = svg.querySelector('[data-ms-layer="eyes-blink"]')
    const hs = hashSeed(seed || 'ambient')
    const periodMs = 4200 + (hs % 900)
    const d = -(hs % periodMs)
    const ambientAnims = []
    const a1 = safeAnimate(eyesOpen, [{ opacity: 1, offset: 0, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 1, offset: 1 }], { duration: periodMs, iterations: Infinity, delay: d })
    const a2 = safeAnimate(eyesBlink, [{ opacity: 0, offset: 0, easing: 'steps(1, end)' }, { opacity: 1, offset: 0.92, easing: 'steps(1, end)' }, { opacity: 0, offset: 0.96, easing: 'steps(1, end)' }, { opacity: 0, offset: 1 }], { duration: periodMs, iterations: Infinity, delay: d })
    if (a1) ambientAnims.push(a1)
    if (a2) ambientAnims.push(a2)
    if (!ambientAnims.length) return undefined
    registerAvAnims(wrap, 'ambient', ambientAnims)
    return () => releaseAvAnims(wrap, 'ambient', ambientAnims)
  }, [motionOff, seed, wrapRef, svgRef])

  useEffect(() => {
    const wrap = wrapRef.current
    const svg = svgRef.current
    const aura = auraRef.current
    if (!wrap || !svg || motionOff || typeof window === 'undefined') return undefined
    const anims = attachPixelMascotWaapi(svg, { animState, idleVariant, seed, size, includeBlink: false })
    const hs = hashSeed(seed || animState)
    if (aura) {
      let auraAnim = null
      if (animState === 'writing' || animState === 'running' || animState === 'coordinating' || animState === 'celebrating') {
        auraAnim = safeAnimate(aura, [{ opacity: 0.44 }, { opacity: 0.8 }, { opacity: 0.44 }], { duration: 1200, iterations: Infinity, delay: -(hs % 1200) })
      } else if (animState === 'thinking' || animState === 'reading' || animState === 'searching' || animState === 'reviewing') {
        auraAnim = safeAnimate(aura, [{ opacity: 0.3 }, { opacity: 0.66 }, { opacity: 0.3 }], { duration: 1850, iterations: Infinity, delay: -(hs % 1850) })
      } else if (animState === 'blocked') {
        auraAnim = safeAnimate(aura, [{ opacity: 0.34, transform: 'scale(0.96)' }, { opacity: 0.88, transform: 'scale(1.04)' }, { opacity: 0.34, transform: 'scale(0.96)' }], { duration: 1300, iterations: Infinity, delay: -(hs % 1300) })
      } else if (animState === 'standby' || animState === 'waiting_tool') {
        auraAnim = safeAnimate(aura, [{ opacity: 0.14 }, { opacity: 0.28 }, { opacity: 0.14 }], { duration: 3600, iterations: Infinity, delay: -(hs % 3600) })
      }
      if (auraAnim) anims.push(auraAnim)
    }
    if (!anims.length) return undefined
    registerAvAnims(wrap, 'state', anims)
    return () => releaseAvAnims(wrap, 'state', anims)
  }, [animState, idleVariant, size, motionOff, seed, wrapRef, svgRef, auraRef])
}

const RoleAvatar = memo(function RoleAvatar({
  role = 'coder',
  memberName = '',
  size = 44,
  retired = false,
  state = '',
  phase = '',
  activityKind = '',
  reaction = '',
  idleVariant = '',
  seed = '',
  animated = true,
  throttled = false,
  className = '',
  onInspect = null,
  inspectLabel = ''
}) {
  const { displayMode, reducedMotion } = useContext(CockpitContext)
  const norm = normalizeAvatarRole(role, '', memberName)
  const persona = getMemberPersona(norm, memberName, seed)
  const pal = getAvatarPalette(norm, persona)
  const rx = resolveMascotReaction({ reaction, state, activityKind })
  const animState = resolveAvatarAnimState({ state, phase, activityKind, role: norm, retired, reaction: rx })
  const resolvedSeed = seed || memberName || `${norm}:${size}`
  const resolvedIdle = resolveIdleVariant(resolvedSeed, norm, idleVariant)
  const effectiveReduced = reducedMotion || prefersReducedMotion()
  const isLive = Boolean(animated) && !throttled && !effectiveReduced && !retired && displayMode !== 'Minimal'
  const wrapRef = useRef(null)
  const svgRef = useRef(null)
  const auraRef = useRef(null)
  const interactive = typeof onInspect === 'function'

  useMascotAvatarWaapi(wrapRef, svgRef, auraRef, {
    animState,
    idleVariant: resolvedIdle,
    size,
    animated: isLive,
    seed: resolvedSeed,
    reducedMotion: effectiveReduced
  })

  return jsxs('span', {
    ref: wrapRef,
    role: interactive ? 'button' : undefined,
    tabIndex: interactive ? 0 : undefined,
    className: joinClasses('hsw-avatar', retired && 'hsw-avatar-retired', interactive && 'hsw-avatar-inspectable', className),
    'data-av-role': norm,
    'data-av-persona': persona.variantId || 'canonical',
    'data-av-state': animState,
    'data-av-reaction': rx || undefined,
    'data-av-idle': animState === 'standby' ? resolvedIdle : undefined,
    'data-av-live': isLive ? '1' : '0',
    'data-av-throttled': throttled ? '1' : undefined,
    'data-av-reduced-motion': effectiveReduced ? '1' : undefined,
    title: interactive ? inspectLabel || undefined : undefined,
    'aria-label': interactive ? inspectLabel || `Inspect ${norm} mascot` : undefined,
    'aria-hidden': interactive ? undefined : 'true',
    onClick: interactive
      ? e => {
          e.stopPropagation()
          onInspect()
        }
      : undefined,
    onKeyDown: interactive
      ? e => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            e.stopPropagation()
            onInspect()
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
    children: [
      jsx('span', { ref: auraRef, className: 'hsw-av-aura' }, 'aura'),
      jsx(
        PixelMascotGlyph,
        {
          role: norm,
          memberName,
          sessionId: seed,
          persona,
          svgRef,
          animState,
          reaction: rx,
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
