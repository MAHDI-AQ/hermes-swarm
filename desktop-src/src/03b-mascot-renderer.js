// ── Unified 64x64 Integer Pixel Grid & Horizontal-Run SVG <path> Compiler ───

export function createPixelGrid(w = PX_SIZE, h = PX_SIZE) {
  return { w, h, buf: new Array(w * h).fill(null) }
}
export const createPixelGrid64 = () => createPixelGrid(64, 64)

export function setPx(g, x, y, col) {
  if (!col) return
  const xi = x | 0
  const yi = y | 0
  if (xi < 0 || yi < 0 || xi >= g.w || yi >= g.h) return
  g.buf[yi * g.w + xi] = col
}

export function fillRect(g, x0, y0, w, h, col) {
  if (!col || w <= 0 || h <= 0) return
  const xs = Math.max(0, x0 | 0)
  const ys = Math.max(0, y0 | 0)
  const xe = Math.min(g.w, (x0 | 0) + (w | 0))
  const ye = Math.min(g.h, (y0 | 0) + (h | 0))
  for (let y = ys; y < ye; y++) {
    const off = y * g.w
    for (let x = xs; x < xe; x++) g.buf[off + x] = col
  }
}

const hline = (g, x, y, w, col) => fillRect(g, x, y, w, 1, col)
const vline = (g, x, y, h, col) => fillRect(g, x, y, 1, h, col)

export function drawSprite(g, x0, y0, rows, charMap) {
  const bx = x0 | 0
  const by = y0 | 0
  for (let ry = 0; ry < rows.length; ry++) {
    const yy = by + ry
    if (yy < 0 || yy >= g.h) continue
    const row = rows[ry]
    const off = yy * g.w
    for (let rx = 0; rx < row.length; rx++) {
      const ch = row[rx]
      if (ch === '.' || ch === ' ') continue
      const col = charMap[ch]
      if (!col) continue
      const xx = bx + rx
      if (xx >= 0 && xx < g.w) g.buf[off + xx] = col
    }
  }
}

/**
 * Compiles a 64x64 pixel grid into compact horizontal-run SVG paths:
 * ONE `<path d="M x y h w v 1 h -w z"/>` per unique color -> razor-sharp integer pixels!
 */
export function compileGridToPaths(grid, colorMap = null) {
  const byColor = new Map()
  const { w, h, buf } = grid
  for (let y = 0; y < h; y++) {
    const off = y * w
    let x = 0
    while (x < w) {
      const raw = buf[off + x]
      if (!raw) {
        x++
        continue
      }
      let end = x + 1
      while (end < w && buf[off + end] === raw) end++
      const fill = colorMap ? colorMap[raw] || raw : raw
      if (fill) {
        let segs = byColor.get(fill)
        if (!segs) {
          segs = []
          byColor.set(fill, segs)
        }
        segs.push(`M${x} ${y}h${end - x}v1h-${end - x}z`)
      }
      x = end
    }
  }
  const out = []
  for (const [fill, segs] of byColor.entries()) {
    out.push({ d: segs.join(''), fill })
  }
  return out
}

const makeLayer = drawFn => {
  const g = createPixelGrid64()
  drawFn(g)
  return compileGridToPaths(g)
}

function paintHeadBase(g, persona, pal, expr) {
  const sk = persona.skin
  const isSharp = persona.faceStyle === 'cool_sharp'
  const isGentle = persona.faceStyle === 'cozy_gentle'
  const blushCol = expr.blush === 'warm' ? sk.blushWarm : sk.blush

  // Slender smooth pixel neck + warm teardrop chin cast shadow (x: 35..40, y: 35..40, ZERO spaces!)
  const neckMap = {
    o: sk.selOut,
    p: sk.base,
    s: sk.softShade,
    d: sk.deepContour
  }
  drawSprite(g, 35, 35, MASCOT_SPRITES.ch_01, neckMap
  )

  // Right ear (smooth 3/4 portrait ear x: 46..49, y: 24..28, ZERO spaces!)
  drawSprite(g, 46, 24, MASCOT_SPRITES.ch_02, neckMap
  )

  // Sculpted VA-11 HALL-A / Coffee Talk smooth 3/4 anime face contour!
  // Zero 1px jaggies; selective warm-plum outlines along soft jaw & chin!
  const faceMap = {
    O: CORE_INK.masterInk,
    o: sk.selOut,
    h: sk.highlight,
    p: sk.base,
    s: sk.softShade,
    d: sk.deepContour
  }
  const faceRows = [
    // x: 27..47 (21px wide), y: 16..35 (20px tall)
    '...o s s s s s s s s s s s s s s o...',
    '..o s p p p p p p p p p p p p p s o..',
    '.o s p p p p p p p p p p p p p p s o.',
    '.o p p p p p p p p p p p p p p p p o.',
    '.o p p p p p p p p p p p p p p p p o.',
    '.o p p p p p p p p p p p p p p p p o.',
    '.o p p p p p p p p p p p p p p p p o.',
    '.o p p p p p p p p p p p p p p p p o.',
    '.o p p p p p p p p p p p p p p p s o.',
    '.o p p p p p p p p p p p p p p p s o.',
    '.o p p p p p p p p p p p p p p p s o.',
    '.o p p p p p p p p p p p p p p p s o.',
    '..o p p p p p p p p p p p p p p s o..',
    '..o p h p p p p p p p p p p p p s o..',
    '...o p p p p p p p p p p p p p s o...',
    isGentle
      ? '...o s p p p p p p p p p p p s s o...'
      : '....o s p p p p p p p p p p p s o....',
    '....o s p p p p p p p p p p s s o....',
    '.....o s p p p p p p p p s s o.......',
    isSharp
      ? '......o o s p p p p s o o............'
      : '......o o s p p p p p s o o..........',
    isSharp
      ? '........o o o o o o.................. '
      : '........o o o o o o o................'
  ].map(r => r.replace(/ /g, ''))

  drawSprite(g, 27, 16, faceRows, faceMap)

  // Delicate 3/4 anime nose pixel tick (2px subtle contour + 1px highlight)
  setPx(g, 35, 28, sk.deepContour)
  setPx(g, 36, 28, sk.softShade)
  setPx(g, 35, 27, sk.highlight)

  // Soft opaque warm rosy cheek ovals under both eyes (staggered 3px+2px, zero slate bleed!)
  fillRect(g, 29, 29, 3, 1, blushCol)
  fillRect(g, 30, 30, 2, 1, blushCol)
  fillRect(g, 41, 29, 4, 1, blushCol)
  fillRect(g, 42, 30, 2, 1, blushCol)
  if (expr.blush === 'warm') {
    setPx(g, 30, 29, sk.blushWarm)
    setPx(g, 42, 29, sk.blushWarm)
    setPx(g, 43, 29, sk.blushWarm)
  }

  // Face Archetype Signature Details (Opaque warm freckles for cozy_gentle, subtle beauty mark for cool_sharp!)
  if (persona.faceStyle === 'cozy_gentle') {
    setPx(g, 29, 29, sk.freckle)
    setPx(g, 31, 30, sk.freckle)
    setPx(g, 42, 30, sk.freckle)
    setPx(g, 44, 29, sk.freckle)
  } else if (persona.faceStyle === 'cool_sharp') {
    // Classic subtle anime beauty mark mole below right outer eye!
    setPx(g, 43, 31, sk.selOut)
  }
}

// ── 2. 7x7 & 7x6 Jewel Pixel Eyes (4 Archetypes + 5 States + Translatable Iris!) ──

function paintEyesOpenFrame(g, persona) {
  const isSharp = persona.faceStyle === 'cool_sharp'
  const isGentle = persona.faceStyle === 'cozy_gentle'
  const em = {
    O: CORE_INK.masterInk,
    a: CORE_INK.softLineInk,
    W: CORE_INK.sclera,
    S: CORE_INK.scleraShade
  }
  // Left Eye (monitor side, 3/4 foreshortened x: 29..34, y: 22..28)
  const leftFrame = isSharp
    ? MASCOT_SPRITES.sp_01
    : isGentle
    ? MASCOT_SPRITES.sp_02
    : MASCOT_SPRITES.sp_03
  // Right Eye (viewer side, lush 7x7 or 7x6 x: 38..45, y: 22..28)
  const rightFrame = isSharp
    ? MASCOT_SPRITES.sp_04
    : isGentle
    ? MASCOT_SPRITES.sp_05
    : MASCOT_SPRITES.sp_06
  const y0 = isSharp || isGentle ? 23 : 22
  drawSprite(g, 29, y0, leftFrame, em)
  drawSprite(g, 38, y0, rightFrame, em)
}

function paintIrisGroup(g, persona, pal, gaze = [0, 0]) {
  const [gx, gy] = gaze
  const isTall = persona.faceStyle === 'bright_anime' || persona.faceStyle === 'lively_wink'
  const isSharp = persona.faceStyle === 'cool_sharp'
  const isWink = persona.faceStyle === 'lively_wink'
  const im = {
    R: pal.eyeRim,
    T: pal.eyeTop,
    M: pal.eyeMid,
    B: pal.eyeBot,
    P: CORE_INK.pupilInk,
    '1': CORE_INK.specPure,
    '2': CORE_INK.specWarm,
    '3': pal.jewelHi
  }
  // Balanced luminous 4px left iris (1x1 crisp catchlight + 1x1 warm lower twinkle -> symmetric jewel color!)
  const leftIris = isTall
    ? MASCOT_SPRITES.sp_07
    : MASCOT_SPRITES.sp_08
  // Lush 6px viewer-side jewel iris (clean interior, 2x2 glossy catchlight + lower pastel crescent!)
  const rightIris = isSharp
    ? MASCOT_SPRITES.sp_09
    : isWink
    ? MASCOT_SPRITES.sp_10
    : isTall
    ? MASCOT_SPRITES.sp_11
    : MASCOT_SPRITES.sp_12
  const y0 = isTall ? 23 : 24
  drawSprite(g, 30 + gx, y0 + gy, leftIris.map(r => r.replace(/ /g, '')), im)
  drawSprite(g, 39 + gx, y0 + gy, rightIris.map(r => r.replace(/ /g, '')), im)
}

function paintEyesBlink(g, persona) {
  const sk = persona.skin
  const bm = { b: sk.base, O: CORE_INK.masterInk, a: CORE_INK.softLineInk }
  // Clean skin veil over eye boxes + serene curved closed eyelash arc!
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  drawSprite(g, 29, 26, MASCOT_SPRITES.ch_03, bm)
  drawSprite(g, 38, 26, MASCOT_SPRITES.ch_04, bm)
}

function paintEyesHappy(g, persona, pal, isDone) {
  const sk = persona.skin
  const hm = { O: CORE_INK.masterInk, g: WORKSTATION_SURFACE.goldBright, j: pal.jewelHi }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  // Joyful ^_^ curved smiling crescent pixel eyes!
  drawSprite(g, 29, 24, MASCOT_SPRITES.ch_05, hm)
  drawSprite(g, 38, 24, MASCOT_SPRITES.ch_06, hm)
  if (isDone) {
    setPx(g, 46, 23, WORKSTATION_SURFACE.goldBright)
    setPx(g, 45, 22, pal.jewelHi)
  }
}

function paintEyesSquint(g, persona, pal) {
  const sk = persona.skin
  const sm = {
    O: CORE_INK.masterInk,
    W: CORE_INK.sclera,
    T: pal.eyeTop,
    M: pal.eyeMid,
    B: pal.eyeBot,
    P: CORE_INK.pupilInk,
    '1': CORE_INK.specPure
  }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  // Sleek analytical narrowed half-lids with bright focused jewel glint!
  drawSprite(g, 29, 24, MASCOT_SPRITES.ch_07, sm)
  drawSprite(g, 38, 24, MASCOT_SPRITES.ch_08, sm)
}

function paintEyesWide(g, persona, pal) {
  const sk = persona.skin
  const wm = {
    O: CORE_INK.masterInk,
    a: CORE_INK.softLineInk,
    W: CORE_INK.sclera,
    R: pal.eyeRim,
    M: pal.eyeMid,
    B: pal.eyeBot,
    P: CORE_INK.pupilInk,
    '1': CORE_INK.specPure
  }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  // Expressive rounded panicked anime ovals (soft corners, zero square sockets!)
  drawSprite(g, 29, 21, MASCOT_SPRITES.ch_09, wm
  )
  drawSprite(g, 38, 21, MASCOT_SPRITES.ch_10, wm
  )
}

// ── 3. Reactive Pixel Eyebrows & Mouths ─────────────────────────────────────

function paintEyebrows(g, persona, browKind) {
  const c = persona.hair.deepShadow
  const m = { c }
  let bL = ['..ccc.', 'cc....']
  let bR = ['.ccc..', '....cc']
  if (browKind === 'focused') {
    bL = ['ccc...', '...cc.']
    bR = ['...ccc', '.cc...']
  } else if (browKind === 'curious') {
    bL = ['.ccc..', 'c...c.']
    bR = ['..ccc.', 'c....c']
  } else if (browKind === 'triumphant') {
    bL = ['.ccc..', 'c...c.']
    bR = ['..ccc.', '.c...c']
  } else if (browKind === 'skeptical') {
    bL = ['......', 'ccccc.']
    bR = ['..cccc', 'cc....']
  } else if (browKind === 'alert') {
    bL = ['...cc.', 'ccc...']
    bR = ['.cc...', '...ccc']
  }
  const yOff = persona.faceStyle === 'lively_wink' ? 19 : 20
  drawSprite(g, 29, yOff, bL, m)
  drawSprite(g, 39, yOff, bR, m)
}

function paintMouth(g, mouthKind) {
  const m = {
    L: CORE_INK.mouthLine,
    I: CORE_INK.mouthInner,
    T: CORE_INK.mouthTongue,
    W: CORE_INK.specPure
  }
  switch (mouthKind) {
    case 'triumphant':
      // Compact beaming cute anime smile with subtle tooth highlight & warm rosy tongue!
      drawSprite(g, 35, 31, MASCOT_SPRITES.ch_11, m)
      break
    case 'cheerful':
      drawSprite(g, 34, 31, MASCOT_SPRITES.ch_12, m)
      break
    case 'curious':
      drawSprite(g, 35, 31, MASCOT_SPRITES.ch_13, m)
      break
    case 'sipping':
      drawSprite(g, 36, 31, MASCOT_SPRITES.ch_14, m)
      break
    case 'surprised':
      drawSprite(g, 35, 31, MASCOT_SPRITES.ch_15, m)
      break
    case 'reviewing':
      drawSprite(g, 35, 31, MASCOT_SPRITES.ch_16, m)
      break
    case 'focused':
    default:
      drawSprite(g, 35, 31, MASCOT_SPRITES.ch_17, m)
      break
  }
}

// ── 4. 10 True Pixel Hairstyles (Back + Front + Pixel Crown Shine Bands!) ──

function hairColorMap(persona, pal) {
  const hr = persona.hair
  return {
    o: hr.selOut,
    D: hr.deepShadow,
    d: hr.shadow,
    b: hr.base,
    h: hr.highlight,
    S: hr.shineBand,
    a: pal.accent,
    A: pal.accentHi,
    j: pal.jewel,
    O: CORE_INK.masterInk
  }
}

function paintHairBack(g, persona, pal) {
  const hm = hairColorMap(persona, pal)
  const st = persona.hairstyle

  // Universal lush back skull volume (x: 25..51, y: 11..36)
  for (let y = 12; y <= 35; y++) {
    const pad = y < 16 ? 16 - y : y > 31 ? y - 31 : 0
    const xL = 25 + pad
    const xR = 51 - pad
    setPx(g, xL, y, hm.o)
    setPx(g, xR, y, hm.o)
    for (let x = xL + 1; x < xR; x++) {
      setPx(g, x, y, y > 30 ? hm.D : y > 24 ? hm.d : hm.b)
    }
  }

  if (st === 'hime_cut') {
    // Sleek long straight princess curtain behind shoulders (x: 24..53, y: 20..49)
    for (let y = 20; y <= 49; y++) {
      setPx(g, 24, y, hm.o)
      setPx(g, 53, y, hm.o)
      for (let x = 25; x <= 52; x++) {
        setPx(g, x, y, x <= 26 || x >= 51 ? hm.d : y >= 40 ? hm.D : hm.b)
      }
      if (y >= 32 && y <= 45) {
        setPx(g, 26, y, hm.b)
        setPx(g, 51, y, hm.h)
      }
    }
  } else if (st === 'half_up_ribbon') {
    // Cascading soft waves behind torso + half-up ribbon bow on upper-right!
    for (let y = 24; y <= 49; y++) {
      const wave = ((y >> 2) & 1) ? 1 : 0
      const xL = 24 + wave
      const xR = 53 - wave
      setPx(g, xL, y, hm.o)
      setPx(g, xR, y, hm.o)
      for (let x = xL + 1; x < xR; x++) {
        setPx(g, x, y, y > 40 ? hm.D : x > 49 ? hm.h : hm.b)
      }
    }
    drawSprite(g, 47, 11, MASCOT_SPRITES.ch_18, hm
    )
  } else if (st === 'high_ponytail') {
    // Dramatic high sweeping pixel ponytail arcing down right (x: 49..61, y: 12..47)!
    drawSprite(g, 47, 11, MASCOT_SPRITES.ch_19, hm
    )
  } else if (st === 'twin_tails') {
    // Left twin-tail (x: 21..27, y: 17..48) + Right bouncy twin-tail (x: 49..60, y: 16..48) + glowing ties!
    drawSprite(g, 21, 16, MASCOT_SPRITES.ch_20, hm
    )
    drawSprite(g, 49, 15, MASCOT_SPRITES.ch_21, hm
    )
  } else if (st === 'studio_bun') {
    // Plump high messy studio bun at top-right (x: 41..54, y: 4..15) pierced by gleaming stylus!
    drawSprite(g, 40, 4, MASCOT_SPRITES.ch_22, hm
    )
    // Soft nape hair wisps
    drawSprite(g, 24, 33, MASCOT_SPRITES.ch_23, hm)
    drawSprite(g, 49, 33, MASCOT_SPRITES.ch_24, hm)
  } else if (st === 'side_braid') {
    // Soft back hair + diagonal woven pixel braid resting down right shoulder (x: 46..54, y: 29..50)!
    for (let y = 26; y <= 42; y++) {
      setPx(g, 25, y, hm.o)
      setPx(g, 51, y, hm.o)
      for (let x = 26; x <= 50; x++) setPx(g, x, y, hm.d)
    }
    // Clean 2x2 interlocking woven pixel braid resting down right shoulder (x: 46..53, y: 29..46)!
    drawSprite(g, 46, 29, MASCOT_SPRITES.ch_25, hm
    )
  } else if (st === 'wolf_cut') {
    // Shaggy fluffy wolf-cut with outward-flicking pixel tips around shoulders!
    drawSprite(g, 22, 29, MASCOT_SPRITES.ch_26, hm
    )
    drawSprite(g, 49, 29, MASCOT_SPRITES.ch_27, hm
    )
    for (let y = 33; y <= 44; y++) {
      fillRect(g, 26, y, 25, 1, hm.D)
    }
  } else if (st === 'shoulder_waves') {
    // Lush S-curved collar-bone waves (x: 23..54, y: 22..46)
    for (let y = 22; y <= 46; y++) {
      const sway = Math.round(Math.sin((y - 22) * 0.45) * 1.4)
      const xL = 24 + sway
      const xR = 52 + sway
      setPx(g, xL, y, hm.o)
      setPx(g, xR, y, hm.o)
      for (let x = xL + 1; x < xR; x++) {
        setPx(g, x, y, x >= xR - 2 ? hm.h : x <= xL + 2 ? hm.b : y > 38 ? hm.D : hm.d)
      }
    }
  } else if (st === 'wavy_bob') {
    // Chic tucked chin-length rounded bob (x: 24..53, y: 20..40)
    for (let y = 20; y <= 39; y++) {
      const curve = y > 34 ? y - 34 : 0
      const xL = 24 + curve
      const xR = 52 - curve
      setPx(g, xL, y, hm.o)
      setPx(g, xR, y, hm.o)
      for (let x = xL + 1; x < xR; x++) {
        setPx(g, x, y, x >= xR - 2 ? hm.h : y > 35 ? hm.D : hm.b)
      }
    }
  } else if (st === 'pixie_ahoge') {
    // Signature bouncy curved pixel ahoge cowlick rising cleanly into y: 4..11!
    drawSprite(g, 36, 4, MASCOT_SPRITES.ch_28, hm
    )
  }
}

function paintHairFront(g, persona, pal) {
  const hm = hairColorMap(persona, pal)
  const sk = persona.skin
  const st = persona.hairstyle

  // Subtle forehead cast shadow directly beneath bangs (1-2px)
  fillRect(g, 29, 19, 18, 1, sk.softShade)

  // Lush rounded crown dome + broken anime double-chevron pixel angel-ring shine!
  // x: 25..51, y: 10..17
  const crownRows = MASCOT_SPRITES.sp_13
  drawSprite(g, 25, 10, crownRows, hm)

  // Hair-style specific curved pixel bangs (organic staggered 2-3px locks, NEVER sawtooth!)
  if (st === 'hime_cut') {
    // Silky blunt princess fringe + squared cheek-hugging hime locks!
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_29, hm
    )
    // Left & right crisp squared hime cheek locks
    for (let y = 18; y <= 36; y++) {
      setPx(g, 25, y, hm.o)
      setPx(g, 26, y, hm.b)
      setPx(g, 27, y, hm.d)
      setPx(g, 28, y, hm.o)
      setPx(g, 46, y, hm.o)
      setPx(g, 47, y, hm.b)
      setPx(g, 48, y, hm.h)
      setPx(g, 49, y, hm.b)
      setPx(g, 50, y, hm.o)
    }
    fillRect(g, 25, 36, 4, 1, hm.o)
    fillRect(g, 46, 36, 5, 1, hm.o)
  } else if (st === 'wavy_bob' || st === 'shoulder_waves') {
    // Airy side-swept anime part bangs + graceful curved cheek locks
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_30, hm
    )
    drawSprite(g, 25, 20, MASCOT_SPRITES.ch_31, hm)
    drawSprite(g, 46, 20, MASCOT_SPRITES.ch_32, hm)
  } else if (st === 'wolf_cut' || st === 'pixie_ahoge') {
    // Dynamic wispy feathered bangs framing brows
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_33, hm
    )
    if (st === 'wolf_cut') {
      drawSprite(g, 25, 20, MASCOT_SPRITES.ch_34, hm)
      drawSprite(g, 46, 20, MASCOT_SPRITES.ch_35, hm)
    } else {
      drawSprite(g, 46, 20, MASCOT_SPRITES.ch_36, hm)
    }
  } else {
    // Classic lush curved studio-anime locks + center delicate wisp (twin_tails, high_ponytail, studio_bun, side_braid, half_up_ribbon)
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_37, hm
    )
    // Soft cheek-framing sidelocks curving inward gently near chin
    drawSprite(g, 25, 20, MASCOT_SPRITES.ch_38, hm)
    drawSprite(g, 46, 20, MASCOT_SPRITES.ch_39, hm)
  }
}

// ── 5. 10 Stylish Pixel Wardrobes (x: 25..52, y: 38..50) ────────────────────

function paintWardrobe(g, persona, pal) {
  const wm = {
    O: CORE_INK.masterInk,
    u: pal.outfit,
    U: pal.outfitHi,
    v: pal.outfitLo,
    V: pal.outfitDeep,
    w: WORKSTATION_SURFACE.shirtWhite,
    W: WORKSTATION_SURFACE.shirtShade,
    a: pal.accent,
    A: pal.accentHi,
    j: pal.jewel,
    D: WORKSTATION_SURFACE.bezelDark,
    R: WORKSTATION_SURFACE.bezelRim,
    s: persona.skin.softShade
  }

  // Sculpted shoulder + upper-chest torso silhouette (x: 26..51, y: 38..49)
  const fillBase = (mainCol, shadeCol) => {
    for (let y = 38; y <= 49; y++) {
      const inset = y === 38 ? 5 : y === 39 ? 3 : y === 40 ? 2 : y === 41 ? 1 : 0
      const xL = 26 + inset
      const xR = 51 - inset
      setPx(g, xL, y, CORE_INK.masterInk)
      setPx(g, xR, y, CORE_INK.masterInk)
      for (let x = xL + 1; x < xR; x++) {
        setPx(g, x, y, x <= xL + 2 || x >= xR - 2 ? shadeCol : mainCol)
      }
    }
    fillRect(g, 31, 38, 15, 1, CORE_INK.masterInk)
  }

  const wType = persona.wardrobe
  if (wType === 'coord_blazer') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(
      g,
      32,
      38,
      MASCOT_SPRITES.sp_14.map(r => r.replace(/I/g, 'U')),
      wm
    )
    // Gold lapel badge
    setPx(g, 45, 43, pal.jewel)
    setPx(g, 46, 43, pal.jewel)
  } else if (wType === 'cyber_hoodie') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 30, 37, MASCOT_SPRITES.ch_40, wm
    )
    // Neon cyber shoulder piping
    for (let y = 41; y <= 48; y++) {
      setPx(g, 29, y, pal.accentHi)
      setPx(g, 48, y, pal.accentHi)
    }
  } else if (wType === 'cozy_cardigan') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 32, 38, MASCOT_SPRITES.ch_41, wm
    )
  } else if (wType === 'street_bomber') {
    fillBase(pal.outfit, pal.outfitDeep)
    // Contrast raglan dark sleeves
    for (let y = 40; y <= 49; y++) {
      fillRect(g, 27, y, 5, 1, pal.outfitDeep)
      fillRect(g, 46, y, 5, 1, pal.outfitDeep)
    }
    drawSprite(g, 32, 38, MASCOT_SPRITES.ch_42, wm
    )
  } else if (wType === 'lab_turtleneck') {
    fillBase(WORKSTATION_SURFACE.shirtWhite, WORKSTATION_SURFACE.shirtShade)
    drawSprite(g, 33, 37, MASCOT_SPRITES.ch_43, wm
    )
    // Chest pocket + colored pen
    fillRect(g, 44, 44, 4, 3, WORKSTATION_SURFACE.shirtShade)
    setPx(g, 45, 43, pal.accent)
    setPx(g, 45, 44, pal.accent)
  } else if (wType === 'knit_beret_sweater') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 31, 38, MASCOT_SPRITES.ch_44, wm
    )
    // Cute knit dash texture
    for (let x = 30; x <= 47; x += 3) {
      setPx(g, x, 45, pal.outfitLo)
      setPx(g, x + 1, 45, pal.outfitLo)
    }
  } else if (wType === 'ops_tech_vest') {
    fillBase(pal.accent, pal.accentLo)
    // Dark tactical vest over role tee
    for (let y = 39; y <= 49; y++) {
      fillRect(g, 31, y, 16, 1, WORKSTATION_SURFACE.bezelDark)
      setPx(g, 31, y, CORE_INK.masterInk)
      setPx(g, 46, y, CORE_INK.masterInk)
      setPx(g, 39, y, WORKSTATION_SURFACE.bezelRim)
    }
    // Harness straps & bright buckle clasps
    for (let y = 39; y <= 49; y++) {
      setPx(g, 34, y, pal.outfitHi)
      setPx(g, 43, y, pal.outfitHi)
    }
    fillRect(g, 33, 43, 3, 2, pal.jewel)
    fillRect(g, 42, 43, 3, 2, pal.jewel)
  } else if (wType === 'studio_tee_phones') {
    fillBase(pal.outfit, pal.outfitLo)
    fillRect(g, 35, 38, 7, 2, persona.skin.softShade)
    fillRect(g, 34, 45, 10, 2, pal.accent)
    // Chunky studio headphones resting around neck!
    drawSprite(g, 31, 39, MASCOT_SPRITES.ch_45, wm
    )
  } else if (wType === 'rolled_vest_shirt') {
    fillBase(WORKSTATION_SURFACE.shirtWhite, WORKSTATION_SURFACE.shirtShade)
    for (let y = 39; y <= 49; y++) {
      fillRect(g, 32, y, 14, 1, pal.outfit)
      setPx(g, 32, y, CORE_INK.masterInk)
      setPx(g, 45, y, CORE_INK.masterInk)
    }
    drawSprite(g, 34, 38, MASCOT_SPRITES.ch_46, wm
    )
  } else {
    // tactical_trench
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 30, 38, MASCOT_SPRITES.ch_47, wm
    )
    // Shoulder epaulette tabs
    fillRect(g, 28, 40, 3, 1, pal.jewel)
    fillRect(g, 47, 40, 3, 1, pal.jewel)
  }
}

// ── 6. 26 Role Signature Pixel Accessories ──────────────────────────────────

function paintAccessory(g, persona, pal) {
  const acc = persona.accessory
  const am = {
    O: CORE_INK.masterInk,
    g: WORKSTATION_SURFACE.goldBright,
    G: WORKSTATION_SURFACE.goldMid,
    S: WORKSTATION_SURFACE.goldShade,
    a: pal.accent,
    A: pal.accentHi,
    j: pal.jewel,
    J: pal.jewelHi,
    w: WORKSTATION_SURFACE.shirtWhite,
    e: WORKSTATION_SURFACE.emerald,
    D: WORKSTATION_SURFACE.bezelDark,
    R: WORKSTATION_SURFACE.bezelRim,
    c: WORKSTATION_SURFACE.cyanSoft,
    l: 'rgba(196,238,255,0.22)'
  }

  const drawGlasses = shape => {
    const fr =
      shape === 'round' || shape === 'scholar'
        ? am.j
        : shape === 'cat'
        ? am.a
        : shape === 'hud'
        ? am.c
        : shape === 'half'
        ? am.O
        : am.A
    // 100% transparent interior ('.') so 7x7 jewel eyes sparkle completely unoccluded!
    // Slim 1px perimeter frames + crisp 1px opaque specular corner glint!
    const gm = { f: fr, g: am.g, w: am.w, A: am.A }
    if (shape === 'round' || shape === 'scholar') {
      drawSprite(g, 28, 22, MASCOT_SPRITES.ch_48, gm)
      drawSprite(g, 37, 22, MASCOT_SPRITES.ch_49, gm)
      fillRect(g, 35, 24, 2, 1, fr)
      if (shape === 'scholar') fillRect(g, 44, 13, 2, 2, am.j)
    } else if (shape === 'cat') {
      drawSprite(g, 28, 22, MASCOT_SPRITES.ch_50, gm)
      drawSprite(g, 37, 22, MASCOT_SPRITES.ch_51, gm)
      fillRect(g, 35, 23, 2, 1, fr)
    } else if (shape === 'half') {
      fillRect(g, 28, 22, 7, 1, am.O)
      fillRect(g, 37, 22, 8, 1, am.O)
      fillRect(g, 35, 22, 2, 1, am.O)
      setPx(g, 29, 23, am.w)
      setPx(g, 38, 23, am.w)
      fillRect(g, 29, 28, 5, 1, am.A)
      fillRect(g, 38, 28, 6, 1, am.A)
    } else {
      // thin / rect / hud
      drawSprite(g, 28, 22, MASCOT_SPRITES.ch_52, gm)
      drawSprite(g, 37, 22, MASCOT_SPRITES.ch_53, gm)
      fillRect(g, 35, 24, 2, 1, fr)
      if (shape === 'hud') fillRect(g, 39, 21, 3, 1, am.g)
    }
  }

  switch (acc) {
    case 'crown':
      drawSprite(g, 32, 4, MASCOT_SPRITES.ch_54, am
      )
      break
    case 'star_halo':
      drawSprite(g, 35, 3, MASCOT_SPRITES.ch_55, am)
      fillRect(g, 30, 9, 5, 1, am.g)
      fillRect(g, 42, 9, 5, 1, am.g)
      break
    case 'captain_star':
      drawSprite(g, 41, 11, MASCOT_SPRITES.ch_56, am)
      break
    case 'thin_glasses':
      drawGlasses('thin')
      break
    case 'chess_pin':
      drawSprite(g, 41, 9, MASCOT_SPRITES.ch_57, am)
      break
    case 'dual_clips':
      fillRect(g, 41, 14, 5, 2, am.a)
      fillRect(g, 42, 17, 4, 2, am.j)
      break
    case 'code_clip':
      drawSprite(g, 40, 13, MASCOT_SPRITES.ch_58, am)
      break
    case 'beret_stylus':
      // Deep berry-contrast artist beret tilted cleanly across left crown so sakura bun shines on right!
      drawSprite(g, 24, 6, MASCOT_SPRITES.ch_59, { ...am, u: pal.outfit, U: pal.outfitHi }
      )
      break
    case 'quill_pin':
      // Tucked neatly into right side-hair (never sticking high like a broken antenna!)
      drawSprite(g, 43, 12, MASCOT_SPRITES.ch_60, am)
      break
    case 'check_glasses':
      drawGlasses('half')
      drawSprite(g, 43, 12, MASCOT_SPRITES.ch_61, am)
      break
    case 'rect_glasses':
      drawGlasses('rect')
      break
    case 'cyber_horns':
      drawSprite(g, 28, 6, MASCOT_SPRITES.ch_62, am)
      drawSprite(g, 44, 6, MASCOT_SPRITES.ch_63, am)
      break
    case 'loupe_clip':
      drawSprite(g, 40, 13, MASCOT_SPRITES.ch_64, am)
      fillRect(g, 45, 15, 3, 1, am.R)
      break
    case 'visor_shield':
      // Crisp opaque neon visor trim + shield emblem (zero semi-transparent forehead smudge!)
      fillRect(g, 29, 14, 17, 1, am.A)
      fillRect(g, 30, 15, 3, 1, am.c)
      drawSprite(g, 44, 13, MASCOT_SPRITES.ch_65, am)
      break
    case 'bolt_pins':
      drawSprite(g, 41, 11, MASCOT_SPRITES.ch_66, am)
      drawSprite(g, 28, 12, MASCOT_SPRITES.ch_67, am)
      break
    case 'aviator_goggles':
    case 'foundry_goggles':
      drawSprite(g, 28, 10, MASCOT_SPRITES.ch_68, am
      )
      break
    case 'scholar_glasses':
      drawGlasses('scholar')
      break
    case 'round_glasses':
      drawGlasses('round')
      break
    case 'comms_ear':
      drawSprite(g, 40, 25, MASCOT_SPRITES.ch_69, am)
      break
    case 'hud_glasses':
      drawGlasses('hud')
      break
    case 'satin_bow':
      drawSprite(g, 41, 11, MASCOT_SPRITES.ch_70, am)
      break
    case 'leaf_pin':
      drawSprite(g, 41, 13, MASCOT_SPRITES.ch_71, am)
      break
    case 'pen_accent':
      // Sleek stylist fountain-pen tucked cleanly into right crown hair!
      drawSprite(g, 42, 13, MASCOT_SPRITES.ch_72, am)
      break
    case 'cat_glasses':
      drawGlasses('cat')
      break
    case 'prism_rings':
      drawSprite(g, 42, 11, MASCOT_SPRITES.ch_73, am)
      drawSprite(g, 29, 12, MASCOT_SPRITES.ch_74, am)
      break
    default:
      break
  }
}

// ── 7. Subtle Atmospheric Monitor Rim-Light Along Outer-Left Edge ONLY (`face-light`) ──

function paintFaceLight(g, pal) {
  // Never cuts vertically across left eye or bangs! Strictly delicate rim pixels on outer cheek/hair!
  const glow = pal.accentHi
  const soft = pal.accentSoft
  // Outer-left hair rim (x=25..26, outside bangs/face)
  setPx(g, 25, 17, soft)
  setPx(g, 25, 18, glow)
  setPx(g, 25, 19, glow)
  setPx(g, 25, 20, soft)
  // Soft lower-left jawline monitor kiss (x=27..28, y=29..33 — safely below left eye!)
  setPx(g, 27, 29, soft)
  setPx(g, 28, 30, glow)
  setPx(g, 28, 31, soft)
  setPx(g, 29, 32, soft)
}

// ── Bounded LRU Layer Caches (Cap 256 — eliminates 135,168 slot allocs/render) ─

const _LAYER_CACHE_CAP = 256
const _charLayerCache = new Map()
const _wsLayerCache = new Map()

const _layerLruGet = (map, key) => {
  if (!map.has(key)) return undefined
  const val = map.get(key)
  map.delete(key)
  map.set(key, val)
  return val
}

const _layerLruSet = (map, key, val, cap = _LAYER_CACHE_CAP) => {
  if (map.has(key)) map.delete(key)
  else if (map.size >= cap) {
    const oldest = map.keys().next().value
    if (oldest !== undefined) map.delete(oldest)
  }
  map.set(key, val)
  return val
}

const _buildCharCacheKey = (p, palette, st, ivKey) => {
  const sk = p.skin || {}
  const hr = p.hair || {}
  return [
    st,
    ivKey,
    p.variantId || p.role || 'coder',
    p.hairstyle || '',
    p.hairRamp || '',
    p.wardrobe || '',
    p.accessory || '',
    p.skinTone || '',
    p.faceStyle || '',
    sk.highlight || '',
    sk.base || '',
    sk.softShade || '',
    sk.deepContour || '',
    sk.blush || '',
    sk.blushWarm || '',
    sk.selOut || '',
    sk.freckle || '',
    hr.shineBand || '',
    hr.highlight || '',
    hr.base || '',
    hr.shadow || '',
    hr.deepShadow || '',
    hr.selOut || '',
    palette.outfit || '',
    palette.outfitHi || '',
    palette.outfitLo || '',
    palette.outfitDeep || '',
    palette.accent || '',
    palette.accentHi || '',
    palette.accentSoft || '',
    palette.accentLo || '',
    palette.jewel || '',
    palette.jewelHi || '',
    palette.eyeRim || '',
    palette.eyeTop || '',
    palette.eyeMid || '',
    palette.eyeBot || ''
  ].join('\u0000')
}

const _buildWsCacheKey = (animState, ivKey, skin, outfit, accent, jewel) =>
  [
    animState,
    ivKey,
    skin.hi,
    skin.base,
    skin.shade,
    skin.deep,
    skin.selOut,
    outfit.hi,
    outfit.base,
    outfit.sleeve,
    outfit.cuff,
    outfit.shade,
    outfit.selOut,
    accent.bright,
    accent.hi,
    accent.mid,
    accent.deep,
    jewel.bright,
    jewel.hi,
    jewel.shade
  ].join('\u0000')

// ── Master Character Layer Builder (Shared Contract with pixel_workstation_anim.mjs) ──

export function buildCharacterLayers({ persona, pal, animState = 'standby', idleVariant = 'coffee' } = {}) {
  const p = persona || getMemberPersona('coder')
  const palette = pal || getAvatarPalette(p.role, p)
  const st = MASCOT_STATES.includes(animState) ? animState : 'standby'
  const ivKey = st === 'standby' ? (idleVariant === 'phone' || idleVariant === 'music' ? idleVariant : 'coffee') : '-'
  const cacheKey = _buildCharCacheKey(p, palette, st, ivKey)
  const cached = _layerLruGet(_charLayerCache, cacheKey)
  if (cached) return cached

  let expr = STATE_EXPR[st] || STATE_EXPR.standby

  // Cozy Standby expressions: gentle downward phone glance, joyful ^_^ music eyes!
  if (st === 'standby' && ivKey === 'phone') {
    expr = { ...expr, gaze: [0, 1], blush: 'warm' }
  } else if (st === 'standby' && ivKey === 'music') {
    expr = { ...expr, eyes: 'happy', brow: 'cheerful', mouth: 'cheerful', blush: 'warm' }
  }

  const layers = Object.freeze({
    eyeMode: expr.eyes,
    hairBack: makeLayer(g => paintHairBack(g, p, palette)),
    torso: makeLayer(g => paintWardrobe(g, p, palette)),
    headBase: makeLayer(g => paintHeadBase(g, p, palette, expr)),
    eyesOpen: makeLayer(g => paintEyesOpenFrame(g, p)),
    iris: makeLayer(g => paintIrisGroup(g, p, palette, expr.gaze)),
    eyesBlink: makeLayer(g => paintEyesBlink(g, p)),
    eyesHappy: makeLayer(g => paintEyesHappy(g, p, palette, st === 'done')),
    eyesSquint: makeLayer(g => paintEyesSquint(g, p, palette)),
    eyesWide: makeLayer(g => paintEyesWide(g, p, palette)),
    brows: makeLayer(g => paintEyebrows(g, p, expr.brow)),
    mouth: makeLayer(g => paintMouth(g, expr.mouth)),
    hairFront: makeLayer(g => paintHairFront(g, p, palette)),
    accessory: makeLayer(g => paintAccessory(g, p, palette)),
    faceLight: makeLayer(g => paintFaceLight(g, palette))
  })
  return _layerLruSet(_charLayerCache, cacheKey, layers, _LAYER_CACHE_CAP)
}

function extractColorRamps(persona, pal) {
  const accentT = parseRgbTuple(
    (persona && persona.accentRgb) || (pal && (pal.accentRgb || pal.fg || (pal.c && pal.c.M))),
    [82, 210, 255]
  )
  const outfitT = parseRgbTuple(
    (persona && persona.outfitRgb) || (pal && (pal.outfitRgb || (pal.c && pal.c.u))),
    [58, 120, 190]
  )
  const jewelT = parseRgbTuple(
    (persona && persona.jewelRgb) || (pal && (pal.jewelRgb || (pal.c && pal.c.j))),
    [255, 218, 104]
  )

  const skinSrc = (persona && persona.skin) || (pal && pal.skin) || {}
  const skin = {
    hi: skinSrc.highlight || 'rgb(255,244,232)',
    base: skinSrc.base || 'rgb(252,224,204)',
    shade: skinSrc.softShade || 'rgb(236,184,162)',
    deep: skinSrc.deepContour || 'rgb(206,136,124)',
    selOut: skinSrc.selOut || 'rgb(76,38,52)'
  }

  const outfit = {
    hi: (pal && pal.outfitHi) || rgb(mix(outfitT, [255, 250, 240], 0.34)),
    base: (pal && pal.outfit) || rgb(outfitT),
    sleeve: (pal && pal.sleeve) || (pal && pal.outfit) || rgb(outfitT),
    cuff: (pal && pal.cuff) || rgb(mix(outfitT, [255, 250, 240], 0.45)),
    shade: (pal && pal.outfitLo) || rgb(mix(outfitT, [24, 16, 46], 0.42)),
    selOut: (pal && pal.outfitDeep) || WS.ink
  }

  const accent = {
    tuple: accentT,
    hi: rgb(mix(accentT, [255, 255, 255], 0.56)),
    bright: rgb(accentT),
    mid: rgb(mix(accentT, [20, 24, 48], 0.35)),
    deep: rgb(mix(accentT, [16, 18, 36], 0.68)),
    glow16: rgb(accentT, 0.16),
    glow28: rgb(accentT, 0.28),
    glow44: rgb(accentT, 0.44),
    glow62: rgb(accentT, 0.62)
  }

  const jewel = {
    tuple: jewelT,
    bright: rgb(jewelT),
    hi: rgb(mix(jewelT, [255, 255, 255], 0.45)),
    shade: rgb(mix(jewelT, [28, 18, 44], 0.45))
  }

  return { skin, outfit, accent, jewel }
}

// ── 1. Backdrop & Ambient Studio Lighting ───────────────────────────────────

function buildBackdropPaths(accent, animState) {
  const g = createPixelGrid64()
  // Crisp twilight studio room backdrop (top wall -> lower horizon)
  fillRect(g, 0, 0, 64, 24, WS.cardBgTop)
  fillRect(g, 0, 24, 64, 23, WS.cardBgMid)
  // Subtle ambient role-tinted back-wall light strip & soft pixel bokeh bands
  const tintTop = animState === 'blocked' ? 'rgba(246,88,108,0.14)' : accent.glow16
  const tintRim = animState === 'blocked' ? 'rgba(250,176,56,0.28)' : accent.glow28
  fillRect(g, 0, 0, 64, 6, tintTop)
  hline(g, 2, 11, 60, WS.wallShelf)
  hline(g, 2, 12, 60, tintRim)
  // Subtle decorative studio pixel pegs / acoustic panel ticks on right wall
  for (let x = 52; x <= 60; x += 4) {
    vline(g, x, 3, 6, 'rgba(122,138,178,0.16)')
  }
  return compileGridToPaths(g)
}

// ── 2. Desk, Large 3/4 OLED Monitor Shell & Ergonomic Mouse ─────────────────

function buildDeskAndMonitorShellPaths(accent, animState) {
  const g = createPixelGrid64()

  // Desk surface (y: 47..63) + stitched desk mat (x: 5..62, y: 49..62)
  hline(g, 0, 47, 64, WS.deskRim)
  fillRect(g, 0, 48, 64, 15, WS.deskTop)
  hline(g, 0, 63, 64, WS.deskEdge)
  // Desk mat with subtle 1px highlight stitch
  fillRect(g, 5, 49, 57, 13, WS.deskMat)
  hline(g, 6, 49, 55, WS.deskMatRim)
  vline(g, 5, 50, 11, WS.deskMatRim)
  // Monitor bounce reflection along desk top rim under screen
  const rimGlow = animState === 'blocked' ? 'rgba(250,176,56,0.52)' : animState === 'standby' ? accent.glow28 : accent.glow44
  hline(g, 3, 47, 22, rimGlow)
  hline(g, 4, 48, 19, animState === 'blocked' ? 'rgba(246,88,108,0.22)' : accent.glow16)

  // Monitor stand (x: 6..18, y: 42..47)
  fillRect(g, 10, 42, 5, 4, WS.bezelDark)
  vline(g, 14, 42, 4, WS.bezelMid)
  vline(g, 10, 42, 4, WS.ink)
  fillRect(g, 6, 46, 13, 2, WS.bezelMid)
  hline(g, 7, 46, 11, WS.bezelHi)
  hline(g, 6, 47, 13, WS.ink)
  setPx(g, 6, 46, WS.ink)
  setPx(g, 18, 46, WS.ink)

  // Large Left 3/4 OLED Monitor Bezel (x: 2..23, y: 14..42)
  // Outer sel-out rounded corners
  fillRect(g, 3, 14, 19, 1, WS.ink)
  fillRect(g, 3, 42, 19, 1, WS.ink)
  vline(g, 2, 15, 27, WS.ink)
  vline(g, 23, 15, 27, WS.ink)
  // Bezel body + angled 3/4 right depth panel (x: 21..22)
  fillRect(g, 3, 15, 20, 27, WS.bezelDark)
  hline(g, 3, 15, 19, WS.bezelMid)
  vline(g, 3, 15, 26, WS.bezelMid)
  vline(g, 21, 15, 26, WS.bezelHi)
  vline(g, 22, 15, 26, WS.bezelMid)
  hline(g, 3, 40, 19, WS.bezelMid)
  hline(g, 3, 41, 19, WS.bezelDark)
  // Bright top-right bezel specular catchlight
  setPx(g, 21, 15, WS.bezelRim)
  setPx(g, 21, 16, WS.bezelRim)
  setPx(g, 20, 15, WS.bezelHi)
  // Inner screen recess (x: 4..20, y: 16..39 -> 17x24 OLED glass!)
  fillRect(g, 4, 16, 17, 24, WS.screenVoid)
  // Tiny power status LED on bottom bezel (x: 19..20, y: 41)
  const ledCol =
    animState === 'blocked'
      ? WS.amber
      : animState === 'done'
        ? WS.emerald
        : animState === 'standby'
          ? WS.violetSoft
          : WS.emerald
  setPx(g, 19, 41, ledCol)
  setPx(g, 20, 41, animState === 'standby' ? WS.bezelMid : WS.emeraldHi)

  // Ergonomic Pixel Mouse (x: 52..61, y: 52..60)
  drawSprite(g, 52, 52, MASCOT_SPRITES.ws_01, {
    o: WS.ink,
    H: WS.mouseHi,
    h: WS.bezelRim,
    B: WS.mouseBody,
    S: WS.mouseShade,
    s: WS.bezelDark,
    w: animState === 'blocked' ? WS.amber : accent.bright
  })

  return compileGridToPaths(g)
}

// ── 3. Large Mechanical Pixel Keyboard (x: 8..50, y: 49..62) ────────────────

function buildKeyboardPaths(accent, animState) {
  const g = createPixelGrid64()
  const isBlocked = animState === 'blocked'
  const isStandby = animState === 'standby'
  const keyAccent = isBlocked ? WS.amber : isStandby ? accent.mid : accent.bright
  const keyAccentHi = isBlocked ? WS.amberHi : isStandby ? accent.bright : accent.hi
  const rgbStrip = isBlocked ? WS.coral : isStandby ? accent.glow44 : accent.bright
  const rgbSpill = isBlocked ? 'rgba(246,88,108,0.28)' : isStandby ? accent.glow16 : accent.glow28

  // Angled sculpted aluminum keyboard frame (x: 8..50, y: 49..61)
  hline(g, 9, 49, 41, WS.ink)
  fillRect(g, 8, 50, 43, 11, WS.ink)
  fillRect(g, 9, 50, 41, 10, WS.keyChassis)
  hline(g, 9, 50, 41, WS.keyChassisHi)
  // Inner keycap well shadow
  fillRect(g, 10, 51, 39, 8, WS.deskEdge)

  // Helper to paint a crisp sculpted 2px-tall pixel keycap
  const drawKey = (x, y, w, hiCol = WS.keyCapHi, bodyCol = WS.keyCap) => {
    hline(g, x, y, w, hiCol)
    hline(g, x, y + 1, w, bodyCol)
  }

  // Row 1 (y: 51..52): Esc (accent) + 11 staggered 2px keys
  drawKey(10, 51, 2, keyAccentHi, keyAccent)
  for (let kx = 13; kx <= 45; kx += 3) {
    drawKey(kx, 51, 2)
  }

  // Row 2 (y: 54..55): Tab (3px) + 9 keys + glowing Enter (4px accent)
  drawKey(10, 54, 3, WS.keyCapHi, WS.keyCapShade)
  for (let kx = 14; kx <= 40; kx += 3) {
    drawKey(kx, 54, 2)
  }
  drawKey(44, 54, 4, keyAccentHi, keyAccent)

  // Row 3 (y: 57..58): Shift (4px) + Ctrl + wide 14px Spacebar + Alt + Arrows
  drawKey(10, 57, 4, WS.keyCapHi, WS.keyCapShade)
  drawKey(15, 57, 2, WS.keyCapHi, WS.keyCapShade)
  drawKey(18, 57, 15, WS.keyCapHi, WS.keyCap) // Wide sculpted Spacebar!
  hline(g, 23, 57, 5, keyAccentHi) // Subtle center spacebar shine
  drawKey(34, 57, 2, WS.keyCapHi, WS.keyCapShade)
  drawKey(37, 57, 2, WS.keyCapHi, WS.keyCapShade)
  // Arrow key cluster (accent tinted)
  drawKey(40, 57, 2, keyAccentHi, keyAccent)
  drawKey(43, 57, 2, keyAccentHi, keyAccent)
  drawKey(46, 57, 2, keyAccentHi, keyAccent)

  // RGB front underglow bar (y: 60) + ambient spill onto desk mat (y: 61..62)
  hline(g, 9, 60, 41, rgbStrip)
  hline(g, 14, 60, 12, isBlocked ? WS.amberHi : accent.hi)
  hline(g, 9, 61, 41, WS.ink)
  hline(g, 10, 62, 39, rgbSpill)

  return compileGridToPaths(g)
}

// ── 4. All 11 Authentic 17x24 OLED Pixel Monitor Scenes (x:4..20, y:16..39) ─

function buildMonitorScenePaths(animState, accent, jewel) {
  const base = createPixelGrid64()
  const anim = createPixelGrid64()

  // Subtle top glass reflection diagonal in base screen
  hline(base, 4, 16, 17, WS.screenDeep)
  setPx(base, 5, 16, 'rgba(255,255,255,0.12)')
  setPx(base, 6, 16, 'rgba(255,255,255,0.08)')

  if (animState === 'writing') {
    // IDE title dots
    setPx(base, 5, 17, WS.coral)
    setPx(base, 7, 17, WS.amber)
    setPx(base, 9, 17, WS.emerald)
    hline(base, 4, 18, 17, 'rgba(114,230,255,0.16)')
    // Syntax-colored scrolling code blocks
    hline(base, 5, 20, 4, WS.violetSoft)
    hline(base, 10, 20, 6, accent.bright)
    hline(base, 7, 22, 3, WS.cyanSoft)
    hline(base, 11, 22, 7, WS.goldBright)
    hline(base, 7, 24, 5, WS.emerald)
    hline(base, 13, 24, 4, WS.whiteSoft)
    hline(base, 5, 26, 3, WS.violetSoft)
    hline(base, 9, 26, 8, accent.hi)
    hline(base, 7, 28, 6, WS.cyanSoft)
    hline(base, 14, 28, 4, WS.coral)
    hline(base, 7, 30, 9, WS.goldBright)
    hline(base, 5, 32, 4, WS.violetSoft)
    hline(base, 10, 32, 6, WS.emerald)
    hline(base, 7, 34, 8, accent.bright)
    hline(base, 5, 36, 5, WS.whiteSoft)
    // Animated live cursor + active line highlight in anim layer
    fillRect(anim, 4, 35, 17, 3, accent.glow28)
    fillRect(anim, 11, 36, 2, 2, WS.whitePure)
    hline(anim, 7, 24, 9, 'rgba(255,255,255,0.18)')
  } else if (animState === 'reading') {
    // Document header + crisp readable paragraphs
    fillRect(base, 5, 17, 10, 2, accent.bright)
    hline(base, 5, 20, 14, WS.whiteSoft)
    hline(base, 5, 22, 12, 'rgba(232,240,255,0.62)')
    hline(base, 5, 24, 14, WS.whiteSoft)
    fillRect(base, 5, 26, 2, 5, accent.bright) // Quote bar
    hline(base, 8, 27, 10, WS.cyanSoft)
    hline(base, 8, 29, 8, WS.cyanSoft)
    hline(base, 5, 33, 13, 'rgba(232,240,255,0.68)')
    hline(base, 5, 35, 11, 'rgba(232,240,255,0.52)')
    hline(base, 5, 37, 14, WS.whiteSoft)
    // Animated horizontal reading highlight bar scanning smoothly down
    fillRect(anim, 4, 21, 17, 3, 'rgba(114,230,255,0.34)')
    hline(anim, 4, 22, 17, 'rgba(255,255,255,0.28)')
  } else if (animState === 'searching') {
    // Search input pill at top + match hits
    fillRect(base, 5, 17, 15, 3, WS.bezelDark)
    hline(base, 6, 18, 9, WS.cyanSoft)
    setPx(base, 18, 18, accent.hi)
    hline(base, 5, 22, 13, 'rgba(232,240,255,0.45)')
    fillRect(base, 9, 22, 4, 1, WS.goldBright)
    hline(base, 5, 25, 14, 'rgba(232,240,255,0.45)')
    fillRect(base, 6, 25, 5, 1, WS.cyanSoft)
    hline(base, 5, 28, 12, 'rgba(232,240,255,0.45)')
    fillRect(base, 11, 28, 4, 1, WS.goldBright)
    hline(base, 5, 31, 14, 'rgba(232,240,255,0.38)')
    hline(base, 5, 34, 10, 'rgba(232,240,255,0.38)')
    // Animated glowing radar reticle + scan sweep
    drawSprite(anim, 7, 23, MASCOT_SPRITES.ws_02, { c: WS.cyanSoft, w: WS.whitePure })
    hline(anim, 4, 26, 17, 'rgba(114,230,255,0.32)')
  } else if (animState === 'running') {
    // Live emerald terminal >_ prompt + output + progress bar
    drawSprite(base, 5, 17, MASCOT_SPRITES.ws_03, { g: WS.emerald })
    hline(base, 12, 19, 7, WS.whiteSoft)
    hline(base, 5, 23, 12, 'rgba(64,226,156,0.52)')
    hline(base, 5, 25, 14, WS.cyanSoft)
    // Progress bar trough at y=36..37
    fillRect(base, 5, 36, 15, 2, WS.bezelDark)
    fillRect(base, 5, 36, 10, 2, WS.emerald)
    // Animated 5-bar live equalizer / build waveform (y: 28..34)
    fillRect(anim, 6, 30, 2, 5, WS.emerald)
    fillRect(anim, 9, 28, 2, 7, WS.emeraldHi)
    fillRect(anim, 12, 31, 2, 4, WS.cyanSoft)
    fillRect(anim, 15, 27, 2, 8, WS.emerald)
    fillRect(anim, 18, 29, 2, 6, WS.emeraldHi)
    fillRect(anim, 15, 36, 3, 2, WS.emeraldHi)
  } else if (animState === 'thinking') {
    // Deep neural constellation nodes connected by dotted lines
    setPx(base, 8, 21, WS.violetSoft)
    setPx(base, 10, 23, 'rgba(194,148,255,0.5)')
    setPx(base, 12, 25, 'rgba(194,148,255,0.5)')
    setPx(base, 15, 22, accent.bright)
    setPx(base, 14, 24, 'rgba(114,230,255,0.5)')
    setPx(base, 11, 29, 'rgba(194,148,255,0.5)')
    setPx(base, 9, 31, 'rgba(194,148,255,0.5)')
    setPx(base, 15, 30, 'rgba(114,230,255,0.5)')
    // Nodes
    fillRect(base, 6, 19, 3, 3, WS.violetDeep)
    setPx(base, 7, 20, WS.violetSoft)
    fillRect(base, 15, 20, 3, 3, accent.mid)
    setPx(base, 16, 21, accent.hi)
    fillRect(base, 7, 32, 3, 3, accent.mid)
    setPx(base, 8, 33, WS.cyanSoft)
    fillRect(base, 15, 32, 3, 3, WS.violetDeep)
    setPx(base, 16, 33, WS.violetSoft)
    // Animated central glowing neural core + orbit sparks
    fillRect(anim, 11, 26, 3, 3, accent.bright)
    setPx(anim, 12, 27, WS.whitePure)
    setPx(anim, 12, 24, WS.goldBright)
    setPx(anim, 12, 30, WS.goldBright)
    setPx(anim, 9, 27, WS.cyanSoft)
    setPx(anim, 15, 27, WS.cyanSoft)
  } else if (animState === 'waiting_tool') {
    // Calm pixel hourglass + orbital ring
    drawSprite(base, 8, 21, MASCOT_SPRITES.ws_04, { r: WS.bezelRim, g: WS.cyanSoft, a: WS.amber })
    // Animated falling sand + orbital dots
    setPx(anim, 12, 25, WS.amberHi)
    setPx(anim, 12, 26, WS.amber)
    setPx(anim, 7, 19, accent.hi)
    setPx(anim, 17, 19, accent.bright)
    setPx(anim, 17, 33, accent.hi)
    setPx(anim, 7, 33, accent.bright)
    hline(anim, 7, 35, 11, accent.glow44)
  } else if (animState === 'coordinating') {
    // Broadcast radar waves + network hub dots
    fillRect(base, 5, 34, 3, 3, accent.bright)
    setPx(base, 6, 35, WS.whitePure)
    // Concentric broadcast arcs
    drawSprite(base, 6, 22, MASCOT_SPRITES.ws_05, { a: accent.glow62 })
    // Outgoing glowing pixel paper-plane pulse on monitor
    drawSprite(anim, 11, 18, MASCOT_SPRITES.ws_06, { w: WS.whitePure, c: accent.bright })
    setPx(anim, 16, 34, WS.emerald)
    setPx(anim, 18, 30, WS.goldBright)
  } else if (animState === 'reviewing') {
    // 4 clean inspector checklist rows
    for (let i = 0; i < 4; i++) {
      const y = 18 + i * 5
      fillRect(base, 5, y, 3, 3, WS.bezelMid)
      setPx(base, 6, y + 1, WS.screenVoid)
      hline(base, 10, y + 1, 9, i === 3 ? 'rgba(232,240,255,0.45)' : WS.whiteSoft)
    }
    // Animated emerald check ticks lighting up!
    for (let i = 0; i < 3; i++) {
      const y = 18 + i * 5
      fillRect(anim, 5, y, 3, 3, WS.emeraldDark)
      setPx(anim, 5, y + 1, WS.emeraldHi)
      setPx(anim, 6, y + 2, WS.emeraldHi)
      setPx(anim, 7, y, WS.emeraldHi)
    }
    hline(anim, 4, 34, 17, 'rgba(64,226,156,0.34)')
  } else if (animState === 'done') {
    // Radiant celebratory emerald checkmark badge + gold stars
    fillRect(base, 6, 20, 13, 13, 'rgba(34,154,108,0.28)')
    hline(base, 7, 20, 11, WS.emerald)
    hline(base, 7, 32, 11, WS.emerald)
    vline(base, 6, 21, 11, WS.emerald)
    vline(base, 18, 21, 11, WS.emerald)
    drawSprite(base, 8, 23, MASCOT_SPRITES.ws_07, { w: WS.whitePure, g: WS.emeraldHi })
    // Animated golden sparkles around screen badge
    setPx(anim, 6, 17, WS.goldBright)
    setPx(anim, 18, 17, WS.goldBright)
    setPx(anim, 6, 36, WS.goldMid)
    setPx(anim, 18, 36, WS.goldBright)
    hline(anim, 9, 36, 7, WS.emerald)
  } else if (animState === 'blocked') {
    // Crimson alert monitor + bold amber warning triangle
    fillRect(base, 4, 16, 17, 24, 'rgba(168,42,64,0.28)')
    drawSprite(base, 7, 21, MASCOT_SPRITES.ws_08, { a: WS.coral, A: WS.amber, '!': WS.ink })
    // Animated alert scanlines
    hline(anim, 4, 18, 17, 'rgba(246,88,108,0.45)')
    hline(anim, 4, 36, 17, 'rgba(250,176,56,0.45)')
  } else {
    // Standby: cozy low-brightness serene aurora screensaver (ZERO $0!)
    fillRect(base, 4, 24, 17, 4, 'rgba(92,84,158,0.24)')
    fillRect(base, 4, 28, 17, 5, accent.glow16)
    hline(base, 5, 26, 12, 'rgba(148,136,226,0.34)')
    hline(base, 7, 29, 13, accent.glow28)
    hline(base, 4, 33, 11, 'rgba(114,230,255,0.20)')
    // Tiny serene twinkling pixel stars
    setPx(anim, 7, 19, 'rgba(255,250,236,0.72)')
    setPx(anim, 16, 21, jewel.hi)
    setPx(anim, 12, 18, 'rgba(210,232,255,0.52)')
    setPx(anim, 18, 35, 'rgba(255,250,236,0.48)')
  }

  return {
    screenContent: compileGridToPaths(base),
    screenAnim: compileGridToPaths(anim)
  }
}

// ── 5. Screen Glow & Directional Face Bounce Light ──────────────────────────

function buildScreenLightPaths(animState, idleVariant, accent) {
  const glow = createPixelGrid64()
  const face = createPixelGrid64()

  const gMain =
    animState === 'blocked'
      ? 'rgba(246,88,108,0.26)'
      : animState === 'done'
        ? 'rgba(64,226,156,0.22)'
        : animState === 'standby'
          ? accent.glow16
          : accent.glow28
  const gEdge =
    animState === 'blocked'
      ? 'rgba(250,176,56,0.16)'
      : animState === 'standby'
        ? 'rgba(148,136,226,0.10)'
        : accent.glow16

  // Monitor ambient spill cone rightward toward face & desk
  fillRect(glow, 4, 16, 17, 24, gEdge)
  vline(glow, 22, 16, 24, gMain)
  vline(glow, 23, 17, 22, gMain)
  vline(glow, 24, 18, 20, gEdge)
  vline(glow, 25, 20, 16, gEdge)
  // Soft screen reflection sheen across desk mat & keyboard left side
  fillRect(glow, 8, 49, 14, 3, gEdge)

  // Pass 2 P0-3: ZERO harsh x=28..29 vertical bar across left eye/bangs!
  // Let pixel_mascot.mjs handle subtle lower-jaw rim light; only emit warm upward pastel phone glow on chin!
  if (animState === 'standby' && idleVariant === 'phone') {
    fillRect(face, 32, 32, 8, 3, WS.phoneGlow)
    hline(face, 33, 31, 6, WS.phoneGlowSoft)
    hline(face, 34, 35, 5, WS.phoneGlow)
  }

  return {
    screenGlow: compileGridToPaths(glow),
    faceLight: compileGridToPaths(face)
  }
}

// ── 6. Expressive Pixel Hands, Grounded Sleeves, Props & 3 Cozy Standby Vignettes ────

function paintForearm(g, x0, y0, x1, y1, outfit) {
  // Continuous integer-pixel forearm connecting shoulder -> wrist with sel-out, highlight, shade & cuff!
  const steps = Math.max(1, Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0)))
  const pts = []
  for (let i = 0; i <= steps; i++) {
    const t = i / steps
    pts.push([Math.round(x0 + (x1 - x0) * t), Math.round(y0 + (y1 - y0) * t)])
  }
  // 1px dark sel-out outer silhouette
  for (const [cx, cy] of pts) {
    fillRect(g, cx - 2, cy - 2, 5, 5, WS.ink)
  }
  // Sleeve base + upper highlight + lower shade
  for (const [cx, cy] of pts) {
    fillRect(g, cx - 1, cy - 1, 3, 3, outfit.sleeve)
    hline(g, cx - 1, cy - 1, 3, outfit.hi)
    hline(g, cx - 1, cy + 1, 3, outfit.shade)
  }
  // Crisp cuff band right at the wrist
  const [wx, wy] = pts[pts.length - 1]
  fillRect(g, wx - 1, wy - 1, 3, 3, outfit.cuff)
  if (pts.length > 2) {
    const [px1, py1] = pts[pts.length - 2]
    setPx(g, px1, py1, outfit.cuff)
  }
}

function paintHand(g, x, y, skin, side = 'left') {
  // Crisp grounded 6x5 pixel hand with hue-shifted skin sel-out
  if (side === 'left') {
    drawSprite(g, x, y, MASCOT_SPRITES.ws_09, {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      s: skin.deep
    })
  } else {
    drawSprite(g, x, y, MASCOT_SPRITES.ws_10, {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      s: skin.deep
    })
  }
}

function paintCeramicMug(g, x, y, accent, skin, outfit, twoHanded = false) {
  // Grounded arms hugging mug from shoulders!
  paintForearm(g, 48, 46, x + 9, y + 5, outfit)
  if (twoHanded) {
    paintForearm(g, 28, 46, x, y + 6, outfit)
  }
  // Cozy VA-11 HALL-A / Coffee Talk ceramic pixel mug (10x9) with glossy shine & role stripe
  drawSprite(g, x, y, MASCOT_SPRITES.ws_11, {
    o: WS.ink,
    H: WS.ceramicHi,
    c: WS.coffeeCrema,
    C: WS.coffeeRich,
    A: accent.bright,
    a: accent.mid,
    M: WS.ceramicMug,
    S: WS.ceramicShade,
    s: WS.bezelRim
  })
  // Rounded C-handle on left side of mug
  drawSprite(g, x - 2, y + 2, MASCOT_SPRITES.ws_12, { o: WS.ink, M: WS.ceramicMug, S: WS.ceramicShade })
  // Right fingers wrapping warm ceramic side
  drawSprite(g, x + 7, y + 3, MASCOT_SPRITES.ws_13, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
  if (twoHanded) {
    // Cozy second hand cradling mug base from left
    drawSprite(g, x - 1, y + 5, MASCOT_SPRITES.ws_14, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
  }
}

function buildHandsAndProps(animState, idleVariant, skin, outfit, accent, jewel) {
  const gPoseA = createPixelGrid64()
  const gPoseB = createPixelGrid64()
  const gAction = createPixelGrid64()
  const gSparks = createPixelGrid64()
  const gHeadphones = createPixelGrid64()

  // Pose A: Left forearm -> striking down (19..24, 52..56), Right forearm -> hovering high (36..41, 49..53)
  paintForearm(gPoseA, 28, 46, 24, 52, outfit)
  paintHand(gPoseA, 19, 52, skin, 'left')
  paintForearm(gPoseA, 48, 46, 41, 50, outfit)
  paintHand(gPoseA, 35, 49, skin, 'right')

  // Pose B: Left forearm -> lifted (21..26, 49..53), Right forearm -> striking down (34..39, 52..56)
  paintForearm(gPoseB, 28, 46, 25, 50, outfit)
  paintHand(gPoseB, 20, 49, skin, 'left')
  paintForearm(gPoseB, 48, 46, 40, 52, outfit)
  paintHand(gPoseB, 34, 52, skin, 'right')

  // Key sparks bursting cleanly ABOVE active keycaps (1px clear of fingertips!) during writing!
  if (animState === 'writing') {
    setPx(gSparks, 17, 49, accent.hi)
    setPx(gSparks, 19, 47, WS.whitePure)
    setPx(gSparks, 16, 51, accent.bright)
    setPx(gSparks, 33, 48, jewel.hi)
    setPx(gSparks, 35, 47, WS.whitePure)
    setPx(gSparks, 32, 50, accent.bright)
    // Pressed-key LED flash underneath keys
    hline(gSparks, 18, 56, 5, accent.glow62)
    hline(gSparks, 34, 56, 5, accent.glow62)
  }

  // Non-writing action poses + all 3 cozy alive Standby vignettes!
  if (animState === 'thinking') {
    // Unmistakable side-profile pondering hand-on-chin + continuous raised forearm!
    paintForearm(gAction, 28, 46, 32, 39, outfit)
    drawSprite(gAction, 31, 32, MASCOT_SPRITES.ws_15, {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      c: outfit.cuff
    })
    // Right arm relaxed on desk rim
    paintForearm(gAction, 48, 46, 46, 50, outfit)
    paintHand(gAction, 42, 49, skin, 'right')
  } else if (animState === 'reading') {
    // Grounded leaning forearms: left resting near desk edge, right scrolling ergonomic pixel mouse
    paintForearm(gAction, 28, 46, 25, 49, outfit)
    paintHand(gAction, 21, 48, skin, 'left')
    paintForearm(gAction, 49, 46, 53, 52, outfit)
    paintHand(gAction, 52, 51, skin, 'right')
  } else if (animState === 'searching') {
    // Alert forward lean: left forearm poised on keyboard, right forearm steering mouse
    paintForearm(gAction, 28, 46, 24, 51, outfit)
    paintHand(gAction, 19, 50, skin, 'left')
    paintForearm(gAction, 49, 46, 54, 52, outfit)
    paintHand(gAction, 52, 51, skin, 'right')
  } else if (animState === 'running') {
    // Focused upright desk watch: grounded forearms poised at keyboard & mouse
    paintForearm(gAction, 28, 46, 25, 51, outfit)
    paintHand(gAction, 21, 50, skin, 'left')
    paintForearm(gAction, 49, 46, 53, 52, outfit)
    paintHand(gAction, 51, 51, skin, 'right')
  } else if (animState === 'waiting_tool') {
    // Holding warm steaming ceramic mug in chest-desk zone + grounded right hand on desk
    paintCeramicMug(gAction, 27, 41, accent, skin, outfit, false)
    paintForearm(gAction, 28, 46, 25, 50, outfit)
    paintHand(gAction, 21, 49, skin, 'left')
  } else if (animState === 'coordinating') {
    // Glowing comms headset ear-mic at R_EAR (47..50, 23..28) + boom mic curving to cheek!
    drawSprite(gHeadphones, 41, 22, MASCOT_SPRITES.ws_16, {
      o: WS.ink,
      M: WS.bezelMid,
      A: accent.bright,
      w: WS.whitePure,
      c: accent.bright,
      W: WS.cyanSoft
    })
    // Warm expressive gesturing left hand + continuous raised forearm!
    paintForearm(gAction, 28, 46, 25, 42, outfit)
    drawSprite(gAction, 20, 36, MASCOT_SPRITES.ws_17, {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      c: outfit.cuff
    })
    paintForearm(gAction, 48, 46, 46, 50, outfit)
    paintHand(gAction, 42, 49, skin, 'right')
  } else if (animState === 'reviewing') {
    // Sharp detective/inspector pose: grounded left forearm holding crisp pixel magnifying loupe!
    paintForearm(gAction, 28, 46, 25, 44, outfit)
    drawSprite(gAction, 19, 33, MASCOT_SPRITES.ws_18, {
      o: WS.ink,
      R: WS.loupeRim,
      S: WS.loupeShade,
      g: WS.cyanSoft,
      W: WS.whitePure,
      M: WS.loupeWood,
      H: skin.hi,
      B: skin.base,
      c: outfit.cuff
    })
    // Right forearm holding golden inspector pen/stylus
    paintForearm(gAction, 48, 46, 46, 50, outfit)
    paintHand(gAction, 41, 49, skin, 'right')
    hline(gAction, 37, 50, 5, WS.goldBright)
    setPx(gAction, 36, 50, WS.whitePure)
  } else if (animState === 'standby') {
    if (idleVariant === 'phone') {
      // Grounded cuffed arms cradling enlarged glowing pastel pixel smartphone (5x7 luminous screen!)
      paintForearm(gAction, 28, 46, 26, 46, outfit)
      paintForearm(gAction, 48, 46, 38, 46, outfit)
      drawSprite(gAction, 27, 37, MASCOT_SPRITES.ws_19, {
        o: WS.ink,
        R: WS.phoneRim,
        W: WS.whitePure,
        S: WS.phoneShell,
        s: WS.phoneScreen,
        p: WS.phonePink,
        m: WS.phoneMint,
        l: WS.phoneLav,
        w: WS.whitePure,
        B: WS.bezelDark
      })
      // Left palm cradling phone + right thumb visibly scrolling!
      drawSprite(gAction, 24, 43, MASCOT_SPRITES.ws_20, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
      drawSprite(gAction, 34, 43, MASCOT_SPRITES.ws_21, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
    } else if (idleVariant === 'music') {
      // Chunky glowing studio pixel headphones with full crisp 1px dark-plum sel-out around headband & BOTH earcups!
      hline(gHeadphones, 30, 7, 17, WS.ink)
      hline(gHeadphones, 28, 8, 21, WS.ink)
      hline(gHeadphones, 29, 8, 19, WS.bezelMid)
      hline(gHeadphones, 31, 8, 15, WS.bezelHi)
      hline(gHeadphones, 35, 8, 7, WS.bezelRim)
      hline(gHeadphones, 29, 9, 19, WS.ink)
      fillRect(gHeadphones, 26, 9, 4, 4, WS.ink)
      fillRect(gHeadphones, 27, 10, 2, 3, WS.bezelMid)
      fillRect(gHeadphones, 47, 9, 4, 4, WS.ink)
      fillRect(gHeadphones, 48, 10, 2, 3, WS.bezelMid)
      fillRect(gHeadphones, 25, 13, 3, 8, WS.ink)
      vline(gHeadphones, 26, 13, 8, WS.bezelHi)
      fillRect(gHeadphones, 48, 13, 3, 8, WS.ink)
      vline(gHeadphones, 49, 13, 8, WS.bezelHi)
      // Left glowing earcup with crisp dark-plum sel-out (x:23..29, y:20..29)
      drawSprite(gHeadphones, 23, 20, MASCOT_SPRITES.ws_22, { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure })
      // Right glowing earcup with crisp dark-plum sel-out (x:47..53, y:20..29)
      drawSprite(gHeadphones, 47, 20, MASCOT_SPRITES.ws_23, { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure, a: WS.ink })
      // Cozy grounded rhythmic forearms tapping on desk
      paintForearm(gAction, 28, 46, 25, 50, outfit)
      paintHand(gAction, 21, 49, skin, 'left')
      paintForearm(gAction, 48, 46, 45, 50, outfit)
      paintHand(gAction, 41, 49, skin, 'right')
    } else {
      // Default cozy Standby vignette: 'coffee' — two-handed warm steaming ceramic mug!
      paintCeramicMug(gAction, 27, 40, accent, skin, outfit, true)
    }
  } else if (animState === 'done') {
    // Grounded celebratory right forearm + crisp V-sign / peace hand (clear V-gap!)
    paintForearm(gAction, 48, 46, 52, 40, outfit)
    drawSprite(gAction, 48, 29, MASCOT_SPRITES.ws_24, {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      c: outfit.cuff
    })
    // Grounded left mini fist-pump!
    paintForearm(gAction, 28, 46, 26, 44, outfit)
    drawSprite(gAction, 22, 40, MASCOT_SPRITES.ws_25, {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      c: outfit.cuff
    })
  } else if (animState === 'blocked') {
    // Grounded startled forearms raised cleanly off keyboard!
    paintForearm(gAction, 28, 46, 25, 45, outfit)
    drawSprite(gAction, 21, 41, MASCOT_SPRITES.ws_26, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, c: outfit.cuff })
    paintForearm(gAction, 48, 46, 50, 45, outfit)
    drawSprite(gAction, 47, 41, MASCOT_SPRITES.ws_27, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, c: outfit.cuff })
  }

  return {
    poseA: compileGridToPaths(gPoseA),
    poseB: compileGridToPaths(gPoseB),
    poseAction: compileGridToPaths(gAction),
    keySparks: compileGridToPaths(gSparks),
    headphonesOverlay: compileGridToPaths(gHeadphones)
  }
}

// ── 7. Foreground Pixel FX Overlays (Sparks, Steam, Notes, Paper Plane, Stars, Sweat-Drop) ─

function buildFxLayers(animState, idleVariant, accent, jewel) {
  const gSparkle = createPixelGrid64()
  const gAlert = createPixelGrid64()
  const gCheck = createPixelGrid64()
  const gSteam = createPixelGrid64()
  const gPackets = createPixelGrid64()
  const gNotes = createPixelGrid64()
  const gRadar = createPixelGrid64()

  if (animState === 'thinking') {
    // Crisp 7x7 rotating pixel cog/gear + rising thought sparks (x: 50..60, y: 5..20)
    drawSprite(gSparkle, 53, 7, MASCOT_SPRITES.ws_28, { g: accent.bright, G: WS.goldBright, w: WS.whitePure })
    // Thought bubble trail dots
    fillRect(gSparkle, 51, 16, 2, 2, accent.hi)
    setPx(gSparkle, 49, 19, WS.whitePure)
    // Secondary mini 4-point star sparkle
    drawSprite(gSparkle, 47, 5, MASCOT_SPRITES.ws_29, { w: WS.whitePure, G: jewel.hi })
  }

  if (animState === 'searching') {
    // Floating crisp cyan pixel magnifying glass badge (x: 53..61, y: 6..14)
    drawSprite(gRadar, 53, 6, MASCOT_SPRITES.ws_30, { c: WS.cyanSoft, W: WS.whitePure })
  }

  if (animState === 'waiting_tool' || (animState === 'standby' && idleVariant === 'coffee')) {
    // Cozy brighter curling warm-white pixel steam wisps rising cleanly above ceramic mug (x: 28..36, y: 29..39)!
    drawSprite(gSteam, 28, 29, MASCOT_SPRITES.ws_31, { W: WS.whitePure, S: WS.steamHi, s: WS.steamSoft })
  }

  if (animState === 'coordinating') {
    // Launching pixel paper-plane + glowing dotted flight trail (x: 49..62, y: 4..16)!
    drawSprite(gPackets, 52, 4, MASCOT_SPRITES.ws_32, { w: WS.whitePure, A: accent.bright })
    // Dotted launch trail
    setPx(gPackets, 50, 12, accent.hi)
    setPx(gPackets, 48, 14, accent.glow62)
    setPx(gPackets, 53, 13, jewel.hi)
  }

  if (animState === 'standby' && idleVariant === 'music') {
    // Crisp floating pixel musical notes ♪ & ♫ (x: 52..62, y: 4..18 & x: 18..24, y: 5..12)!
    drawSprite(gNotes, 53, 5, MASCOT_SPRITES.ws_33, { a: accent.bright, w: WS.whitePure })
    drawSprite(gNotes, 19, 6, MASCOT_SPRITES.ws_34, { j: jewel.bright, w: WS.whitePure })
  }

  if (animState === 'reviewing') {
    // Crisp emerald verification sparkle near loupe/monitor
    drawSprite(gCheck, 54, 7, MASCOT_SPRITES.ws_35, { g: WS.emerald, w: WS.emeraldHi, W: WS.whitePure })
  }

  if (animState === 'done') {
    // Celebratory floating golden 4-point pixel stars + emerald check badge!
    drawSprite(gCheck, 53, 4, MASCOT_SPRITES.ws_36, { y: WS.goldBright, W: WS.whitePure, g: WS.goldMid })
    drawSprite(gCheck, 24, 5, MASCOT_SPRITES.ws_37, { y: WS.goldBright, W: WS.whitePure })
    drawSprite(gCheck, 57, 15, MASCOT_SPRITES.ws_38, { g: WS.emerald, W: WS.whitePure })
    setPx(gCheck, 50, 11, WS.goldBright)
  }

  if (animState === 'blocked') {
    // Crisp 1px dark-plum sel-out blue anime sweat-drop shifted cleanly off hair edge (x:50..55, y:16..23)!
    drawSprite(gAlert, 50, 16, MASCOT_SPRITES.ws_39, { o: WS.ink, W: WS.sweatHi, m: WS.sweatMid, d: WS.sweatDeep, D: WS.sweatDeep })
    // Sharp bold 9x9 amber '!' warning triangle (x: 53..61, y: 4..12)
    drawSprite(gAlert, 53, 4, MASCOT_SPRITES.ws_40, { o: WS.ink, A: WS.amber })
    // Crisp crimson top/corner alert accent pixels
    setPx(gAlert, 57, 3, WS.coral)
    setPx(gAlert, 52, 12, WS.coral)
    setPx(gAlert, 62, 12, WS.coral)
  }

  return {
    fxSparkle: compileGridToPaths(gSparkle),
    fxAlert: compileGridToPaths(gAlert),
    fxCheck: compileGridToPaths(gCheck),
    fxSteam: compileGridToPaths(gSteam),
    fxPackets: compileGridToPaths(gPackets),
    fxNotes: compileGridToPaths(gNotes),
    fxRadar: compileGridToPaths(gRadar)
  }
}

// ── Unified Workstation Layer Builder ───────────────────────────────────────

export function buildWorkstationLayers({
  animState = 'writing',
  idleVariant = 'coffee',
  persona = null,
  pal = null
} = {}) {
  const { skin, outfit, accent, jewel } = extractColorRamps(persona, pal)
  const ivKey = animState === 'standby' ? (idleVariant === 'phone' || idleVariant === 'music' ? idleVariant : 'coffee') : '-'
  const cacheKey = _buildWsCacheKey(animState, ivKey, skin, outfit, accent, jewel)
  const cached = _layerLruGet(_wsLayerCache, cacheKey)
  if (cached) return cached

  const backdrop = buildBackdropPaths(accent, animState)
  const deskBg = buildDeskAndMonitorShellPaths(accent, animState)
  const { screenContent, screenAnim } = buildMonitorScenePaths(animState, accent, jewel)
  const { screenGlow, faceLight } = buildScreenLightPaths(animState, ivKey, accent)
  const keyboardFg = buildKeyboardPaths(accent, animState)
  const { poseA, poseB, poseAction, keySparks, headphonesOverlay } = buildHandsAndProps(
    animState,
    ivKey,
    skin,
    outfit,
    accent,
    jewel
  )
  const fx = buildFxLayers(animState, ivKey, accent, jewel)

  const layers = Object.freeze({
    backdrop,
    deskBg,
    screenContent,
    screenAnim,
    screenGlow,
    faceLight,
    keyboardFg,
    keySparks,
    poseA,
    poseB,
    poseAction,
    headphonesOverlay,
    fx: Object.freeze(fx)
  })
  return _layerLruSet(_wsLayerCache, cacheKey, layers, _LAYER_CACHE_CAP)
}
