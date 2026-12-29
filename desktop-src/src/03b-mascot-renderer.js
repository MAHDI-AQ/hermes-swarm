// ── Unified 64x64 Integer Pixel Grid & Horizontal-Run SVG <path> Compiler ───

const createPixelGrid = (w = PX_SIZE, h = PX_SIZE) => ({ w, h, buf: new Array(w * h).fill(null) })
const createPixelGrid64 = () => createPixelGrid(64, 64)

const setPx = (g, x, y, col) => {
  if (!col) return
  const xi = x | 0
  const yi = y | 0
  if (xi < 0 || yi < 0 || xi >= g.w || yi >= g.h) return
  g.buf[yi * g.w + xi] = col
}

const fillRect = (g, x0, y0, w, h, col) => {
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

const drawSprite = (g, x0, y0, rows, charMap) => {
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

const compileGridToPaths = (grid, colorMap = null) => {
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
  for (const [fill, segs] of byColor.entries()) out.push({ d: segs.join(''), fill })
  return out
}

const makeLayer = drawFn => {
  const g = createPixelGrid64()
  drawFn(g)
  return compileGridToPaths(g)
}

const FACE_BASE_TOP = [
  '...osssssssssssssso...',
  '..ospppppppppppppso..',
  '.ospppppppppppppppso.',
  '.opppppppppppppppppo.',
  '.opppppppppppppppppo.',
  '.opppppppppppppppppo.',
  '.opppppppppppppppppo.',
  '.opppppppppppppppppo.',
  '.oppppppppppppppppso.',
  '.oppppppppppppppppso.',
  '.oppppppppppppppppso.',
  '.oppppppppppppppppso.',
  '..oppppppppppppppso..',
  '..ophppppppppppppso..',
  '...oppppppppppppso...'
]

const paintHeadBase = (g, persona, pal, expr) => {
  const sk = persona.skin
  const isSharp = persona.faceStyle === 'cool_sharp'
  const isGentle = persona.faceStyle === 'cozy_gentle'
  const blushCol = expr.blush === 'warm' ? sk.blushWarm : sk.blush
  const neckMap = { o: sk.selOut, p: sk.base, s: sk.softShade, d: sk.deepContour }
  drawSprite(g, 35, 35, MASCOT_SPRITES.ch_01, neckMap)
  drawSprite(g, 46, 24, MASCOT_SPRITES.ch_02, neckMap)
  const faceMap = { O: CORE_INK.masterInk, o: sk.selOut, h: sk.highlight, p: sk.base, s: sk.softShade, d: sk.deepContour }
  const faceRows = [
    ...FACE_BASE_TOP,
    isGentle ? '...osppppppppppppsso...' : '....osppppppppppppso....',
    '....ospppppppppppsso....',
    '.....ospppppppppsso.......',
    isSharp ? '......oosppppsoo............' : '......oospppppsoo..........',
    isSharp ? '........oooooo..................' : '........ooooooo................'
  ]
  drawSprite(g, 27, 16, faceRows, faceMap)
  setPx(g, 35, 28, sk.deepContour)
  setPx(g, 36, 28, sk.softShade)
  setPx(g, 35, 27, sk.highlight)
  fillRect(g, 29, 29, 3, 1, blushCol)
  fillRect(g, 30, 30, 2, 1, blushCol)
  fillRect(g, 41, 29, 4, 1, blushCol)
  fillRect(g, 42, 30, 2, 1, blushCol)
  if (expr.blush === 'warm') {
    setPx(g, 30, 29, sk.blushWarm)
    setPx(g, 42, 29, sk.blushWarm)
    setPx(g, 43, 29, sk.blushWarm)
  }
  if (persona.faceStyle === 'cozy_gentle') {
    setPx(g, 29, 29, sk.freckle)
    setPx(g, 31, 30, sk.freckle)
    setPx(g, 42, 30, sk.freckle)
    setPx(g, 44, 29, sk.freckle)
  } else if (persona.faceStyle === 'cool_sharp') {
    setPx(g, 43, 31, sk.selOut)
  }
}

const paintEyesOpenFrame = (g, persona) => {
  const isSharp = persona.faceStyle === 'cool_sharp'
  const isGentle = persona.faceStyle === 'cozy_gentle'
  const em = { O: CORE_INK.masterInk, a: CORE_INK.softLineInk, W: CORE_INK.sclera, S: CORE_INK.scleraShade }
  const leftFrame = isSharp ? MASCOT_SPRITES.sp_01 : isGentle ? MASCOT_SPRITES.sp_02 : MASCOT_SPRITES.sp_03
  const rightFrame = isSharp ? MASCOT_SPRITES.sp_04 : isGentle ? MASCOT_SPRITES.sp_05 : MASCOT_SPRITES.sp_06
  const y0 = isSharp || isGentle ? 23 : 22
  drawSprite(g, 29, y0, leftFrame, em)
  drawSprite(g, 38, y0, rightFrame, em)
}

const paintIrisGroup = (g, persona, pal, gaze = [0, 0]) => {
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
  const leftIris = isTall ? MASCOT_SPRITES.sp_07 : MASCOT_SPRITES.sp_08
  const rightIris = isSharp ? MASCOT_SPRITES.sp_09 : isWink ? MASCOT_SPRITES.sp_10 : isTall ? MASCOT_SPRITES.sp_11 : MASCOT_SPRITES.sp_12
  const y0 = isTall ? 23 : 24
  drawSprite(g, 30 + gx, y0 + gy, leftIris, im)
  drawSprite(g, 39 + gx, y0 + gy, rightIris, im)
}

const paintEyesBlink = (g, persona) => {
  const sk = persona.skin
  const bm = { b: sk.base, O: CORE_INK.masterInk, a: CORE_INK.softLineInk }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  drawSprite(g, 29, 26, MASCOT_SPRITES.ch_03, bm)
  drawSprite(g, 38, 26, MASCOT_SPRITES.ch_04, bm)
}

const paintEyesHappy = (g, persona, pal, isCelebrate) => {
  const sk = persona.skin
  const hm = { O: CORE_INK.masterInk, g: WS.goldBright, j: pal.jewelHi }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  drawSprite(g, 29, 24, MASCOT_SPRITES.ch_05, hm)
  drawSprite(g, 38, 24, MASCOT_SPRITES.ch_06, hm)
  if (isCelebrate) {
    setPx(g, 46, 23, WS.goldBright)
    setPx(g, 45, 22, pal.jewelHi)
  }
}

const paintEyesSquint = (g, persona, pal) => {
  const sk = persona.skin
  const sm = { O: CORE_INK.masterInk, W: CORE_INK.sclera, T: pal.eyeTop, M: pal.eyeMid, B: pal.eyeBot, P: CORE_INK.pupilInk, '1': CORE_INK.specPure }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  drawSprite(g, 29, 24, MASCOT_SPRITES.ch_07, sm)
  drawSprite(g, 38, 24, MASCOT_SPRITES.ch_08, sm)
}

const paintEyesWide = (g, persona, pal) => {
  const sk = persona.skin
  const wm = { O: CORE_INK.masterInk, a: CORE_INK.softLineInk, W: CORE_INK.sclera, R: pal.eyeRim, M: pal.eyeMid, B: pal.eyeBot, P: CORE_INK.pupilInk, '1': CORE_INK.specPure }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  drawSprite(g, 29, 21, MASCOT_SPRITES.ch_09, wm)
  drawSprite(g, 38, 21, MASCOT_SPRITES.ch_10, wm)
}

const paintEyebrows = (g, persona, browKind) => {
  const m = { c: persona.hair.deepShadow }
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

const MOUTH_SPRITE_BY_KIND = {
  triumphant: [35, MASCOT_SPRITES.ch_11],
  cheerful: [34, MASCOT_SPRITES.ch_12],
  curious: [35, MASCOT_SPRITES.ch_13],
  sipping: [36, MASCOT_SPRITES.ch_14],
  surprised: [35, MASCOT_SPRITES.ch_15],
  reviewing: [35, MASCOT_SPRITES.ch_16],
  focused: [35, MASCOT_SPRITES.ch_17]
}

const paintMouth = (g, mouthKind) => {
  const m = { L: CORE_INK.mouthLine, I: CORE_INK.mouthInner, T: CORE_INK.mouthTongue, W: CORE_INK.specPure }
  const [x, sp] = MOUTH_SPRITE_BY_KIND[mouthKind] || MOUTH_SPRITE_BY_KIND.focused
  drawSprite(g, x, 31, sp, m)
}

const hairColorMap = (persona, pal) => {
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

const paintHairBack = (g, persona, pal) => {
  const hm = hairColorMap(persona, pal)
  const st = persona.hairstyle
  for (let y = 12; y <= 35; y++) {
    const pad = y < 16 ? 16 - y : y > 31 ? y - 31 : 0
    const xL = 25 + pad
    const xR = 51 - pad
    setPx(g, xL, y, hm.o)
    setPx(g, xR, y, hm.o)
    for (let x = xL + 1; x < xR; x++) setPx(g, x, y, y > 30 ? hm.D : y > 24 ? hm.d : hm.b)
  }
  if (st === 'hime_cut') {
    for (let y = 20; y <= 49; y++) {
      setPx(g, 24, y, hm.o)
      setPx(g, 53, y, hm.o)
      for (let x = 25; x <= 52; x++) setPx(g, x, y, x <= 26 || x >= 51 ? hm.d : y >= 40 ? hm.D : hm.b)
      if (y >= 32 && y <= 45) {
        setPx(g, 26, y, hm.b)
        setPx(g, 51, y, hm.h)
      }
    }
  } else if (st === 'half_up_ribbon') {
    for (let y = 24; y <= 49; y++) {
      const wave = (y >> 2) & 1 ? 1 : 0
      const xL = 24 + wave
      const xR = 53 - wave
      setPx(g, xL, y, hm.o)
      setPx(g, xR, y, hm.o)
      for (let x = xL + 1; x < xR; x++) setPx(g, x, y, y > 40 ? hm.D : x > 49 ? hm.h : hm.b)
    }
    drawSprite(g, 47, 11, MASCOT_SPRITES.ch_18, hm)
  } else if (st === 'high_ponytail') {
    drawSprite(g, 47, 11, MASCOT_SPRITES.ch_19, hm)
  } else if (st === 'twin_tails') {
    drawSprite(g, 21, 16, MASCOT_SPRITES.ch_20, hm)
    drawSprite(g, 49, 15, MASCOT_SPRITES.ch_21, hm)
  } else if (st === 'studio_bun') {
    drawSprite(g, 40, 4, MASCOT_SPRITES.ch_22, hm)
    drawSprite(g, 24, 33, MASCOT_SPRITES.ch_23, hm)
    drawSprite(g, 49, 33, MASCOT_SPRITES.ch_24, hm)
  } else if (st === 'side_braid') {
    for (let y = 26; y <= 42; y++) {
      setPx(g, 25, y, hm.o)
      setPx(g, 51, y, hm.o)
      for (let x = 26; x <= 50; x++) setPx(g, x, y, hm.d)
    }
    drawSprite(g, 46, 29, MASCOT_SPRITES.ch_25, hm)
  } else if (st === 'wolf_cut') {
    drawSprite(g, 22, 29, MASCOT_SPRITES.ch_26, hm)
    drawSprite(g, 49, 29, MASCOT_SPRITES.ch_27, hm)
    for (let y = 33; y <= 44; y++) fillRect(g, 26, y, 25, 1, hm.D)
  } else if (st === 'shoulder_waves') {
    for (let y = 22; y <= 46; y++) {
      const sway = Math.round(Math.sin((y - 22) * 0.45) * 1.4)
      const xL = 24 + sway
      const xR = 52 + sway
      setPx(g, xL, y, hm.o)
      setPx(g, xR, y, hm.o)
      for (let x = xL + 1; x < xR; x++) setPx(g, x, y, x >= xR - 2 ? hm.h : x <= xL + 2 ? hm.b : y > 38 ? hm.D : hm.d)
    }
  } else if (st === 'wavy_bob') {
    for (let y = 20; y <= 39; y++) {
      const curve = y > 34 ? y - 34 : 0
      const xL = 24 + curve
      const xR = 52 - curve
      setPx(g, xL, y, hm.o)
      setPx(g, xR, y, hm.o)
      for (let x = xL + 1; x < xR; x++) setPx(g, x, y, x >= xR - 2 ? hm.h : y > 35 ? hm.D : hm.b)
    }
  } else if (st === 'pixie_ahoge') {
    drawSprite(g, 36, 4, MASCOT_SPRITES.ch_28, hm)
  }
}

const paintHairFront = (g, persona, pal) => {
  const hm = hairColorMap(persona, pal)
  const st = persona.hairstyle
  fillRect(g, 29, 19, 18, 1, persona.skin.softShade)
  drawSprite(g, 25, 10, MASCOT_SPRITES.sp_13, hm)
  if (st === 'hime_cut') {
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_29, hm)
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
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_30, hm)
    drawSprite(g, 25, 20, MASCOT_SPRITES.ch_31, hm)
    drawSprite(g, 46, 20, MASCOT_SPRITES.ch_32, hm)
  } else if (st === 'wolf_cut' || st === 'pixie_ahoge') {
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_33, hm)
    if (st === 'wolf_cut') {
      drawSprite(g, 25, 20, MASCOT_SPRITES.ch_34, hm)
      drawSprite(g, 46, 20, MASCOT_SPRITES.ch_35, hm)
    } else {
      drawSprite(g, 46, 20, MASCOT_SPRITES.ch_36, hm)
    }
  } else {
    drawSprite(g, 26, 17, MASCOT_SPRITES.ch_37, hm)
    drawSprite(g, 25, 20, MASCOT_SPRITES.ch_38, hm)
    drawSprite(g, 46, 20, MASCOT_SPRITES.ch_39, hm)
  }
}

const paintWardrobe = (g, persona, pal) => {
  const wm = {
    O: CORE_INK.masterInk,
    u: pal.outfit,
    U: pal.outfitHi,
    v: pal.outfitLo,
    V: pal.outfitDeep,
    w: WS.shirtWhite,
    W: WS.shirtShade,
    a: pal.accent,
    A: pal.accentHi,
    j: pal.jewel,
    D: WS.bezelDark,
    R: WS.bezelRim,
    s: persona.skin.softShade
  }
  const fillBase = (mainCol, shadeCol) => {
    for (let y = 38; y <= 49; y++) {
      const inset = y === 38 ? 5 : y === 39 ? 3 : y === 40 ? 2 : y === 41 ? 1 : 0
      const xL = 26 + inset
      const xR = 51 - inset
      setPx(g, xL, y, CORE_INK.masterInk)
      setPx(g, xR, y, CORE_INK.masterInk)
      for (let x = xL + 1; x < xR; x++) setPx(g, x, y, x <= xL + 2 || x >= xR - 2 ? shadeCol : mainCol)
    }
    fillRect(g, 31, 38, 15, 1, CORE_INK.masterInk)
  }
  const wType = persona.wardrobe
  if (wType === 'coord_blazer') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 32, 38, MASCOT_SPRITES.sp_14, wm)
    setPx(g, 45, 43, pal.jewel)
    setPx(g, 46, 43, pal.jewel)
  } else if (wType === 'cyber_hoodie') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 30, 37, MASCOT_SPRITES.ch_40, wm)
    for (let y = 41; y <= 48; y++) {
      setPx(g, 29, y, pal.accentHi)
      setPx(g, 48, y, pal.accentHi)
    }
  } else if (wType === 'cozy_cardigan') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 32, 38, MASCOT_SPRITES.ch_41, wm)
  } else if (wType === 'street_bomber') {
    fillBase(pal.outfit, pal.outfitDeep)
    for (let y = 40; y <= 49; y++) {
      fillRect(g, 27, y, 5, 1, pal.outfitDeep)
      fillRect(g, 46, y, 5, 1, pal.outfitDeep)
    }
    drawSprite(g, 32, 38, MASCOT_SPRITES.ch_42, wm)
  } else if (wType === 'lab_turtleneck') {
    fillBase(WS.shirtWhite, WS.shirtShade)
    drawSprite(g, 33, 37, MASCOT_SPRITES.ch_43, wm)
    fillRect(g, 44, 44, 4, 3, WS.shirtShade)
    setPx(g, 45, 43, pal.accent)
    setPx(g, 45, 44, pal.accent)
  } else if (wType === 'knit_beret_sweater') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 31, 38, MASCOT_SPRITES.ch_44, wm)
    for (let x = 30; x <= 47; x += 3) {
      setPx(g, x, 45, pal.outfitLo)
      setPx(g, x + 1, 45, pal.outfitLo)
    }
  } else if (wType === 'ops_tech_vest') {
    fillBase(pal.accent, pal.accentLo)
    for (let y = 39; y <= 49; y++) {
      fillRect(g, 31, y, 16, 1, WS.bezelDark)
      setPx(g, 31, y, CORE_INK.masterInk)
      setPx(g, 46, y, CORE_INK.masterInk)
      setPx(g, 39, y, WS.bezelRim)
      setPx(g, 34, y, pal.outfitHi)
      setPx(g, 43, y, pal.outfitHi)
    }
    fillRect(g, 33, 43, 3, 2, pal.jewel)
    fillRect(g, 42, 43, 3, 2, pal.jewel)
  } else if (wType === 'studio_tee_phones') {
    fillBase(pal.outfit, pal.outfitLo)
    fillRect(g, 35, 38, 7, 2, persona.skin.softShade)
    fillRect(g, 34, 45, 10, 2, pal.accent)
    drawSprite(g, 31, 39, MASCOT_SPRITES.ch_45, wm)
  } else if (wType === 'rolled_vest_shirt') {
    fillBase(WS.shirtWhite, WS.shirtShade)
    for (let y = 39; y <= 49; y++) {
      fillRect(g, 32, y, 14, 1, pal.outfit)
      setPx(g, 32, y, CORE_INK.masterInk)
      setPx(g, 45, y, CORE_INK.masterInk)
    }
    drawSprite(g, 34, 38, MASCOT_SPRITES.ch_46, wm)
  } else {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(g, 30, 38, MASCOT_SPRITES.ch_47, wm)
    fillRect(g, 28, 40, 3, 1, pal.jewel)
    fillRect(g, 47, 40, 3, 1, pal.jewel)
  }
}

const paintAccessory = (g, persona, pal) => {
  const acc = persona.accessory
  const am = {
    O: CORE_INK.masterInk,
    g: WS.goldBright,
    G: WS.goldMid,
    S: WS.goldShade,
    a: pal.accent,
    A: pal.accentHi,
    j: pal.jewel,
    J: pal.jewelHi,
    w: WS.shirtWhite,
    e: WS.emerald,
    D: WS.bezelDark,
    R: WS.bezelRim,
    c: WS.cyanSoft,
    l: 'rgba(196,238,255,0.22)'
  }
  const drawGlasses = shape => {
    const fr = shape === 'round' || shape === 'scholar' ? am.j : shape === 'cat' ? am.a : shape === 'hud' ? am.c : shape === 'half' ? am.O : am.A
    const gm = { f: fr, g: am.g, w: am.w, A: am.A }
    if (shape === 'round' || shape === 'scholar') {
      drawSprite(g, 28, 22, MASCOT_SPRITES.ch_48, gm)
      drawSprite(g, 37, 22, MASCOT_SPRITES.ch_49, gm)
      fillRect(g, 35, 24, 2, 1, fr)
      if (shape === 'scholar') fillRect(g, 44, 13, 2, 2, am.j)
    } else if (shape === 'half') {
      fillRect(g, 28, 22, 7, 1, am.O)
      fillRect(g, 37, 22, 8, 1, am.O)
      fillRect(g, 35, 22, 2, 1, am.O)
      setPx(g, 29, 23, am.w)
      setPx(g, 38, 23, am.w)
      fillRect(g, 29, 28, 5, 1, am.A)
      fillRect(g, 38, 28, 6, 1, am.A)
    } else {
      drawSprite(g, 28, 22, MASCOT_SPRITES.ch_50, gm)
      drawSprite(g, 37, 22, MASCOT_SPRITES.ch_51, gm)
      fillRect(g, 35, shape === 'cat' ? 23 : 24, 2, 1, fr)
      if (shape === 'hud') fillRect(g, 39, 21, 3, 1, am.g)
    }
  }
  switch (acc) {
    case 'crown': drawSprite(g, 32, 4, MASCOT_SPRITES.ch_54, am); break
    case 'star_halo':
      drawSprite(g, 35, 3, MASCOT_SPRITES.ch_55, am)
      fillRect(g, 30, 9, 5, 1, am.g)
      fillRect(g, 42, 9, 5, 1, am.g)
      break
    case 'captain_star': drawSprite(g, 41, 11, MASCOT_SPRITES.ch_56, am); break
    case 'thin_glasses': drawGlasses('thin'); break
    case 'chess_pin': drawSprite(g, 41, 9, MASCOT_SPRITES.ch_57, am); break
    case 'dual_clips':
      fillRect(g, 41, 14, 5, 2, am.a)
      fillRect(g, 42, 17, 4, 2, am.j)
      break
    case 'code_clip': drawSprite(g, 40, 13, MASCOT_SPRITES.ch_58, am); break
    case 'beret_stylus': drawSprite(g, 24, 6, MASCOT_SPRITES.ch_59, { ...am, u: pal.outfit, U: pal.outfitHi }); break
    case 'quill_pin': drawSprite(g, 43, 12, MASCOT_SPRITES.ch_60, am); break
    case 'check_glasses':
      drawGlasses('half')
      drawSprite(g, 43, 12, MASCOT_SPRITES.ch_61, am)
      break
    case 'rect_glasses': drawGlasses('rect'); break
    case 'cyber_horns':
      drawSprite(g, 28, 6, MASCOT_SPRITES.ch_62, am)
      drawSprite(g, 44, 6, MASCOT_SPRITES.ch_63, am)
      break
    case 'loupe_clip':
      drawSprite(g, 40, 13, MASCOT_SPRITES.ch_64, am)
      fillRect(g, 45, 15, 3, 1, am.R)
      break
    case 'visor_shield':
      fillRect(g, 29, 14, 17, 1, am.A)
      fillRect(g, 30, 15, 3, 1, am.c)
      drawSprite(g, 44, 13, MASCOT_SPRITES.ch_65, am)
      break
    case 'bolt_pins':
      drawSprite(g, 41, 11, MASCOT_SPRITES.ch_66, am)
      drawSprite(g, 28, 12, MASCOT_SPRITES.ch_67, am)
      break
    case 'aviator_goggles':
    case 'foundry_goggles': drawSprite(g, 28, 10, MASCOT_SPRITES.ch_68, am); break
    case 'scholar_glasses': drawGlasses('scholar'); break
    case 'round_glasses': drawGlasses('round'); break
    case 'comms_ear': drawSprite(g, 40, 25, MASCOT_SPRITES.ch_69, am); break
    case 'hud_glasses': drawGlasses('hud'); break
    case 'satin_bow': drawSprite(g, 41, 11, MASCOT_SPRITES.ch_70, am); break
    case 'leaf_pin': drawSprite(g, 41, 13, MASCOT_SPRITES.ch_71, am); break
    case 'pen_accent': drawSprite(g, 42, 13, MASCOT_SPRITES.ch_72, am); break
    case 'cat_glasses': drawGlasses('cat'); break
    case 'prism_rings':
      drawSprite(g, 42, 11, MASCOT_SPRITES.ch_73, am)
      drawSprite(g, 29, 12, MASCOT_SPRITES.ch_74, am)
      break
    default: break
  }
}

const paintFaceLight = (g, pal) => {
  const glow = pal.accentHi
  const soft = pal.accentSoft
  setPx(g, 25, 17, soft)
  setPx(g, 25, 18, glow)
  setPx(g, 25, 19, glow)
  setPx(g, 25, 20, soft)
  setPx(g, 27, 29, soft)
  setPx(g, 28, 30, glow)
  setPx(g, 28, 31, soft)
  setPx(g, 29, 32, soft)
}

const _LAYER_CACHE_CAP = 256
const _makeLayerCache = () => {
  if (SdkNs && typeof SdkNs.LruCache === 'function') {
    const inst = new SdkNs.LruCache(_LAYER_CACHE_CAP)
    return {
      get: key => inst.get(key),
      set: (key, val) => {
        inst.set(key, val)
        return val
      }
    }
  }
  const map = new Map()
  return {
    get: key => _lruGet(map, key),
    set: (key, val) => _lruSet(map, key, val, _LAYER_CACHE_CAP)
  }
}
const _charLayerCache = _makeLayerCache()
const _wsLayerCache = _makeLayerCache()

const buildCharacterLayers = ({ persona, pal, animState = 'standby', idleVariant = 'coffee' } = {}) => {
  const p = persona || getMemberPersona('coder')
  const palette = pal || getAvatarPalette(p.role, p)
  const st = MASCOT_STATES.includes(animState) ? animState : 'standby'
  const ivKey = st === 'standby' ? (idleVariant === 'phone' || idleVariant === 'music' ? idleVariant : 'coffee') : '-'
  const cacheKey = `${st}|${ivKey}|${p.variantId || p.role}|${palette.outfit}|${palette.accent}`
  const cached = _charLayerCache.get(cacheKey)
  if (cached) return cached

  let expr = STATE_EXPR[st] || STATE_EXPR.standby
  if (st === 'standby' && ivKey === 'phone') expr = { ...expr, gaze: [0, 1], blush: 'warm' }
  else if (st === 'standby' && ivKey === 'music') expr = { ...expr, eyes: 'happy', brow: 'cheerful', mouth: 'cheerful', blush: 'warm' }

  const layers = Object.freeze({
    eyeMode: expr.eyes,
    hairBack: makeLayer(g => paintHairBack(g, p, palette)),
    torso: makeLayer(g => paintWardrobe(g, p, palette)),
    headBase: makeLayer(g => paintHeadBase(g, p, palette, expr)),
    eyesOpen: makeLayer(g => paintEyesOpenFrame(g, p)),
    iris: makeLayer(g => paintIrisGroup(g, p, palette, expr.gaze)),
    eyesBlink: makeLayer(g => paintEyesBlink(g, p)),
    eyesHappy: makeLayer(g => paintEyesHappy(g, p, palette, st === 'done' || st === 'celebrating')),
    eyesSquint: makeLayer(g => paintEyesSquint(g, p, palette)),
    eyesWide: makeLayer(g => paintEyesWide(g, p, palette)),
    brows: makeLayer(g => paintEyebrows(g, p, expr.brow)),
    mouth: makeLayer(g => paintMouth(g, expr.mouth)),
    hairFront: makeLayer(g => paintHairFront(g, p, palette)),
    accessory: makeLayer(g => paintAccessory(g, p, palette)),
    faceLight: makeLayer(g => paintFaceLight(g, palette))
  })
  return _charLayerCache.set(cacheKey, layers)
}

const extractColorRamps = (persona, pal) => {
  const accentT = parseRgbTuple((persona && persona.accentRgb) || (pal && pal.fg), [82, 210, 255])
  const outfitT = parseRgbTuple((persona && persona.outfitRgb) || (pal && pal.outfit), [58, 120, 190])
  const jewelT = parseRgbTuple((persona && persona.jewelRgb) || (pal && pal.jewel), [255, 218, 104])
  const skinSrc = (persona && persona.skin) || (pal && pal.skin) || SKIN_TONES.warm_peach
  const skin = {
    hi: skinSrc.highlight,
    base: skinSrc.base,
    shade: skinSrc.softShade,
    deep: skinSrc.deepContour,
    selOut: skinSrc.selOut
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

const buildBackdropPaths = (accent, animState, reaction) => {
  const g = createPixelGrid64()
  fillRect(g, 0, 0, 64, 24, WS.cardBgTop)
  fillRect(g, 0, 24, 64, 23, WS.cardBgMid)
  const isAlert = animState === 'blocked'
  const isCelebrate = animState === 'celebrating'
  const tintTop = isAlert
    ? reaction === '429'
      ? 'rgba(250,176,56,0.16)'
      : 'rgba(246,88,108,0.16)'
    : isCelebrate
      ? 'rgba(255,218,104,0.16)'
      : accent.glow16
  const tintRim = isAlert
    ? 'rgba(250,176,56,0.32)'
    : isCelebrate
      ? 'rgba(64,226,156,0.32)'
      : accent.glow28
  fillRect(g, 0, 0, 64, 6, tintTop)
  hline(g, 2, 11, 60, WS.wallShelf)
  hline(g, 2, 12, 60, tintRim)
  for (let x = 52; x <= 60; x += 4) vline(g, x, 3, 6, 'rgba(122,138,178,0.16)')
  return compileGridToPaths(g)
}

const buildDeskAndMonitorShellPaths = (accent, animState) => {
  const g = createPixelGrid64()
  hline(g, 0, 47, 64, WS.deskRim)
  fillRect(g, 0, 48, 64, 15, WS.deskTop)
  hline(g, 0, 63, 64, WS.deskEdge)
  fillRect(g, 5, 49, 57, 13, WS.deskMat)
  hline(g, 6, 49, 55, WS.deskMatRim)
  vline(g, 5, 50, 11, WS.deskMatRim)
  const rimGlow = animState === 'blocked' ? 'rgba(250,176,56,0.52)' : animState === 'standby' ? accent.glow28 : accent.glow44
  hline(g, 3, 47, 22, rimGlow)
  hline(g, 4, 48, 19, animState === 'blocked' ? 'rgba(246,88,108,0.22)' : accent.glow16)
  fillRect(g, 10, 42, 5, 4, WS.bezelDark)
  vline(g, 14, 42, 4, WS.bezelMid)
  vline(g, 10, 42, 4, WS.ink)
  fillRect(g, 6, 46, 13, 2, WS.bezelMid)
  hline(g, 7, 46, 11, WS.bezelHi)
  hline(g, 6, 47, 13, WS.ink)
  setPx(g, 6, 46, WS.ink)
  setPx(g, 18, 46, WS.ink)
  fillRect(g, 3, 14, 19, 1, WS.ink)
  fillRect(g, 3, 42, 19, 1, WS.ink)
  vline(g, 2, 15, 27, WS.ink)
  vline(g, 23, 15, 27, WS.ink)
  fillRect(g, 3, 15, 20, 27, WS.bezelDark)
  hline(g, 3, 15, 19, WS.bezelMid)
  vline(g, 3, 15, 26, WS.bezelMid)
  vline(g, 21, 15, 26, WS.bezelHi)
  vline(g, 22, 15, 26, WS.bezelMid)
  hline(g, 3, 40, 19, WS.bezelMid)
  hline(g, 3, 41, 19, WS.bezelDark)
  setPx(g, 21, 15, WS.bezelRim)
  setPx(g, 21, 16, WS.bezelRim)
  setPx(g, 20, 15, WS.bezelHi)
  fillRect(g, 4, 16, 17, 24, WS.screenVoid)
  const ledCol = animState === 'blocked' ? WS.amber : animState === 'standby' ? WS.violetSoft : WS.emerald
  setPx(g, 19, 41, ledCol)
  setPx(g, 20, 41, animState === 'standby' ? WS.bezelMid : WS.emeraldHi)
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

const buildKeyboardPaths = (accent, animState) => {
  const g = createPixelGrid64()
  const isBlocked = animState === 'blocked'
  const isStandby = animState === 'standby'
  const keyAccent = isBlocked ? WS.amber : isStandby ? accent.mid : accent.bright
  const keyAccentHi = isBlocked ? WS.amberHi : isStandby ? accent.bright : accent.hi
  const rgbStrip = isBlocked ? WS.coral : animState === 'celebrating' ? WS.goldBright : isStandby ? accent.glow44 : accent.bright
  const rgbSpill = isBlocked ? 'rgba(246,88,108,0.28)' : isStandby ? accent.glow16 : accent.glow28
  hline(g, 9, 49, 41, WS.ink)
  fillRect(g, 8, 50, 43, 11, WS.ink)
  fillRect(g, 9, 50, 41, 10, WS.keyChassis)
  hline(g, 9, 50, 41, WS.keyChassisHi)
  fillRect(g, 10, 51, 39, 8, WS.deskEdge)
  const drawKey = (x, y, w, hiCol = WS.keyCapHi, bodyCol = WS.keyCap) => {
    hline(g, x, y, w, hiCol)
    hline(g, x, y + 1, w, bodyCol)
  }
  drawKey(10, 51, 2, keyAccentHi, keyAccent)
  for (let kx = 13; kx <= 45; kx += 3) drawKey(kx, 51, 2)
  drawKey(10, 54, 3, WS.keyCapHi, WS.keyCapShade)
  for (let kx = 14; kx <= 40; kx += 3) drawKey(kx, 54, 2)
  drawKey(44, 54, 4, keyAccentHi, keyAccent)
  drawKey(10, 57, 4, WS.keyCapHi, WS.keyCapShade)
  drawKey(15, 57, 2, WS.keyCapHi, WS.keyCapShade)
  drawKey(18, 57, 15, WS.keyCapHi, WS.keyCap)
  hline(g, 23, 57, 5, keyAccentHi)
  drawKey(34, 57, 2, WS.keyCapHi, WS.keyCapShade)
  drawKey(37, 57, 2, WS.keyCapHi, WS.keyCapShade)
  drawKey(40, 57, 2, keyAccentHi, keyAccent)
  drawKey(43, 57, 2, keyAccentHi, keyAccent)
  drawKey(46, 57, 2, keyAccentHi, keyAccent)
  hline(g, 9, 60, 41, rgbStrip)
  hline(g, 14, 60, 12, isBlocked ? WS.amberHi : accent.hi)
  hline(g, 9, 61, 41, WS.ink)
  hline(g, 10, 62, 39, rgbSpill)
  return compileGridToPaths(g)
}

const buildMonitorScenePaths = (animState, accent, jewel, reaction = '') => {
  const base = createPixelGrid64()
  const anim = createPixelGrid64()
  hline(base, 4, 16, 17, WS.screenDeep)
  setPx(base, 5, 16, 'rgba(255,255,255,0.12)')
  setPx(base, 6, 16, 'rgba(255,255,255,0.08)')

  if (animState === 'writing') {
    setPx(base, 5, 17, WS.coral)
    setPx(base, 7, 17, WS.amber)
    setPx(base, 9, 17, WS.emerald)
    hline(base, 4, 18, 17, 'rgba(114,230,255,0.16)')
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
    fillRect(anim, 4, 35, 17, 3, accent.glow28)
    fillRect(anim, 11, 36, 2, 2, WS.whitePure)
    hline(anim, 7, 24, 9, 'rgba(255,255,255,0.18)')
  } else if (animState === 'reading') {
    fillRect(base, 5, 17, 10, 2, accent.bright)
    hline(base, 5, 20, 14, WS.whiteSoft)
    hline(base, 5, 22, 12, 'rgba(232,240,255,0.62)')
    hline(base, 5, 24, 14, WS.whiteSoft)
    fillRect(base, 5, 26, 2, 5, accent.bright)
    hline(base, 8, 27, 10, WS.cyanSoft)
    hline(base, 8, 29, 8, WS.cyanSoft)
    hline(base, 5, 33, 13, 'rgba(232,240,255,0.68)')
    hline(base, 5, 35, 11, 'rgba(232,240,255,0.52)')
    hline(base, 5, 37, 14, WS.whiteSoft)
    fillRect(anim, 4, 21, 17, 3, 'rgba(114,230,255,0.34)')
    hline(anim, 4, 22, 17, 'rgba(255,255,255,0.28)')
  } else if (animState === 'searching') {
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
    drawSprite(anim, 7, 23, MASCOT_SPRITES.ws_02, { c: WS.cyanSoft, w: WS.whitePure })
    hline(anim, 4, 26, 17, 'rgba(114,230,255,0.32)')
  } else if (animState === 'running') {
    drawSprite(base, 5, 17, MASCOT_SPRITES.ws_03, { g: WS.emerald })
    hline(base, 12, 19, 7, WS.whiteSoft)
    hline(base, 5, 23, 12, 'rgba(64,226,156,0.52)')
    hline(base, 5, 25, 14, WS.cyanSoft)
    fillRect(base, 5, 36, 15, 2, WS.bezelDark)
    fillRect(base, 5, 36, 10, 2, WS.emerald)
    fillRect(anim, 6, 30, 2, 5, WS.emerald)
    fillRect(anim, 9, 28, 2, 7, WS.emeraldHi)
    fillRect(anim, 12, 31, 2, 4, WS.cyanSoft)
    fillRect(anim, 15, 27, 2, 8, WS.emerald)
    fillRect(anim, 18, 29, 2, 6, WS.emeraldHi)
    fillRect(anim, 15, 36, 3, 2, WS.emeraldHi)
  } else if (animState === 'thinking') {
    setPx(base, 8, 21, WS.violetSoft)
    setPx(base, 10, 23, 'rgba(194,148,255,0.5)')
    setPx(base, 12, 25, 'rgba(194,148,255,0.5)')
    setPx(base, 15, 22, accent.bright)
    setPx(base, 14, 24, 'rgba(114,230,255,0.5)')
    setPx(base, 11, 29, 'rgba(194,148,255,0.5)')
    setPx(base, 9, 31, 'rgba(194,148,255,0.5)')
    setPx(base, 15, 30, 'rgba(114,230,255,0.5)')
    fillRect(base, 6, 19, 3, 3, WS.violetDeep)
    setPx(base, 7, 20, WS.violetSoft)
    fillRect(base, 15, 20, 3, 3, accent.mid)
    setPx(base, 16, 21, accent.hi)
    fillRect(base, 7, 32, 3, 3, accent.mid)
    setPx(base, 8, 33, WS.cyanSoft)
    fillRect(base, 15, 32, 3, 3, WS.violetDeep)
    setPx(base, 16, 33, WS.violetSoft)
    fillRect(anim, 11, 26, 3, 3, accent.bright)
    setPx(anim, 12, 27, WS.whitePure)
    setPx(anim, 12, 24, WS.goldBright)
    setPx(anim, 12, 30, WS.goldBright)
    setPx(anim, 9, 27, WS.cyanSoft)
    setPx(anim, 15, 27, WS.cyanSoft)
  } else if (animState === 'waiting_tool') {
    drawSprite(base, 8, 21, MASCOT_SPRITES.ws_04, { r: WS.bezelRim, g: WS.cyanSoft, a: WS.amber })
    setPx(anim, 12, 25, WS.amberHi)
    setPx(anim, 12, 26, WS.amber)
    setPx(anim, 7, 19, accent.hi)
    setPx(anim, 17, 19, accent.bright)
    setPx(anim, 17, 33, accent.hi)
    setPx(anim, 7, 33, accent.bright)
    hline(anim, 7, 35, 11, accent.glow44)
  } else if (animState === 'coordinating') {
    fillRect(base, 5, 34, 3, 3, accent.bright)
    setPx(base, 6, 35, WS.whitePure)
    drawSprite(base, 6, 22, MASCOT_SPRITES.ws_05, { a: accent.glow62 })
    drawSprite(anim, 11, 18, MASCOT_SPRITES.ws_06, { w: WS.whitePure, c: accent.bright })
    setPx(anim, 16, 34, WS.emerald)
    setPx(anim, 18, 30, WS.goldBright)
  } else if (animState === 'reviewing') {
    for (let i = 0; i < 4; i++) {
      const y = 18 + i * 5
      fillRect(base, 5, y, 3, 3, WS.bezelMid)
      setPx(base, 6, y + 1, WS.screenVoid)
      hline(base, 10, y + 1, 9, i === 3 ? 'rgba(232,240,255,0.45)' : WS.whiteSoft)
    }
    for (let i = 0; i < 3; i++) {
      const y = 18 + i * 5
      fillRect(anim, 5, y, 3, 3, WS.emeraldDark)
      setPx(anim, 5, y + 1, WS.emeraldHi)
      setPx(anim, 6, y + 2, WS.emeraldHi)
      setPx(anim, 7, y, WS.emeraldHi)
    }
    hline(anim, 4, 34, 17, 'rgba(64,226,156,0.34)')
  } else if (animState === 'done' || animState === 'celebrating') {
    fillRect(base, 6, 20, 13, 13, animState === 'celebrating' ? 'rgba(255,218,104,0.28)' : 'rgba(34,154,108,0.28)')
    hline(base, 7, 20, 11, animState === 'celebrating' ? WS.goldBright : WS.emerald)
    hline(base, 7, 32, 11, WS.emerald)
    vline(base, 6, 21, 11, WS.emerald)
    vline(base, 18, 21, 11, WS.emerald)
    drawSprite(base, 8, 23, MASCOT_SPRITES.ws_07, { w: WS.whitePure, g: animState === 'celebrating' ? WS.goldBright : WS.emeraldHi })
    setPx(anim, 6, 17, WS.goldBright)
    setPx(anim, 18, 17, WS.goldBright)
    setPx(anim, 6, 36, WS.goldMid)
    setPx(anim, 18, 36, WS.goldBright)
    if (animState === 'celebrating') {
      setPx(anim, 12, 17, WS.emeraldHi)
      setPx(anim, 5, 26, WS.violetSoft)
      setPx(anim, 19, 26, WS.cyanSoft)
    }
    hline(anim, 9, 36, 7, WS.emerald)
  } else if (animState === 'blocked') {
    const bgTint = reaction === '429' ? 'rgba(250,176,56,0.24)' : 'rgba(168,42,64,0.3)'
    fillRect(base, 4, 16, 17, 24, bgTint)
    if (reaction === '429') {
      drawSprite(base, 8, 21, MASCOT_SPRITES.ws_04, { r: WS.amber, g: WS.coral, a: WS.amberHi })
      hline(anim, 4, 18, 17, 'rgba(250,176,56,0.52)')
      hline(anim, 4, 36, 17, 'rgba(250,176,56,0.52)')
    } else if (reaction === 'conflict') {
      drawSprite(base, 7, 21, MASCOT_SPRITES.ws_08, { a: WS.coral, A: WS.amber, '!': WS.ink })
      hline(anim, 5, 34, 6, WS.coral)
      hline(anim, 14, 34, 6, WS.cyanSoft)
      hline(anim, 4, 18, 17, 'rgba(246,88,108,0.5)')
    } else {
      drawSprite(base, 7, 21, MASCOT_SPRITES.ws_08, { a: WS.coral, A: reaction === '402' ? WS.goldBright : WS.amber, '!': WS.ink })
      hline(anim, 4, 18, 17, 'rgba(246,88,108,0.48)')
      hline(anim, 4, 36, 17, 'rgba(250,176,56,0.48)')
    }
  } else {
    fillRect(base, 4, 24, 17, 4, 'rgba(92,84,158,0.24)')
    fillRect(base, 4, 28, 17, 5, accent.glow16)
    hline(base, 5, 26, 12, 'rgba(148,136,226,0.34)')
    hline(base, 7, 29, 13, accent.glow28)
    hline(base, 4, 33, 11, 'rgba(114,230,255,0.2)')
    setPx(anim, 7, 19, 'rgba(255,250,236,0.72)')
    setPx(anim, 16, 21, jewel.hi)
    setPx(anim, 12, 18, 'rgba(210,232,255,0.52)')
    setPx(anim, 18, 35, 'rgba(255,250,236,0.48)')
  }
  return { screenContent: compileGridToPaths(base), screenAnim: compileGridToPaths(anim) }
}

const buildScreenLightPaths = (animState, idleVariant, accent) => {
  const glow = createPixelGrid64()
  const face = createPixelGrid64()
  const gMain =
    animState === 'blocked'
      ? 'rgba(246,88,108,0.26)'
      : animState === 'done' || animState === 'celebrating'
        ? 'rgba(64,226,156,0.22)'
        : animState === 'standby'
          ? accent.glow16
          : accent.glow28
  const gEdge =
    animState === 'blocked'
      ? 'rgba(250,176,56,0.16)'
      : animState === 'standby'
        ? 'rgba(148,136,226,0.1)'
        : accent.glow16
  fillRect(glow, 4, 16, 17, 24, gEdge)
  vline(glow, 22, 16, 24, gMain)
  vline(glow, 23, 17, 22, gMain)
  vline(glow, 24, 18, 20, gEdge)
  vline(glow, 25, 20, 16, gEdge)
  fillRect(glow, 8, 49, 14, 3, gEdge)
  if (animState === 'standby' && idleVariant === 'phone') {
    fillRect(face, 32, 32, 8, 3, WS.phoneGlow)
    hline(face, 33, 31, 6, WS.phoneGlowSoft)
    hline(face, 34, 35, 5, WS.phoneGlow)
  }
  return { screenGlow: compileGridToPaths(glow), faceLight: compileGridToPaths(face) }
}

const paintForearm = (g, x0, y0, x1, y1, outfit) => {
  const steps = Math.max(1, Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0)))
  const pts = []
  for (let i = 0; i <= steps; i++) {
    const t = i / steps
    pts.push([Math.round(x0 + (x1 - x0) * t), Math.round(y0 + (y1 - y0) * t)])
  }
  for (const [cx, cy] of pts) fillRect(g, cx - 2, cy - 2, 5, 5, WS.ink)
  for (const [cx, cy] of pts) {
    fillRect(g, cx - 1, cy - 1, 3, 3, outfit.sleeve)
    hline(g, cx - 1, cy - 1, 3, outfit.hi)
    hline(g, cx - 1, cy + 1, 3, outfit.shade)
  }
  const [wx, wy] = pts[pts.length - 1]
  fillRect(g, wx - 1, wy - 1, 3, 3, outfit.cuff)
  if (pts.length > 2) setPx(g, pts[pts.length - 2][0], pts[pts.length - 2][1], outfit.cuff)
}

const paintHand = (g, x, y, skin, side = 'left') => {
  const sp = side === 'left' ? MASCOT_SPRITES.ws_09 : MASCOT_SPRITES.ws_10
  drawSprite(g, x, y, sp, { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep })
}

const paintCeramicMug = (g, x, y, accent, skin, outfit, twoHanded = false) => {
  paintForearm(g, 48, 46, x + 9, y + 5, outfit)
  if (twoHanded) paintForearm(g, 28, 46, x, y + 6, outfit)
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
  drawSprite(g, x - 2, y + 2, MASCOT_SPRITES.ws_12, { o: WS.ink, M: WS.ceramicMug, S: WS.ceramicShade })
  const handMap = { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff }
  drawSprite(g, x + 7, y + 3, MASCOT_SPRITES.ws_13, handMap)
  if (twoHanded) drawSprite(g, x - 1, y + 5, MASCOT_SPRITES.ws_14, handMap)
}

const buildHandsAndProps = (animState, idleVariant, skin, outfit, accent, jewel) => {
  const gPoseA = createPixelGrid64()
  const gPoseB = createPixelGrid64()
  const gAction = createPixelGrid64()
  const gSparks = createPixelGrid64()
  const gHeadphones = createPixelGrid64()
  const hm = { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff }

  paintForearm(gPoseA, 28, 46, 24, 52, outfit)
  paintHand(gPoseA, 19, 52, skin, 'left')
  paintForearm(gPoseA, 48, 46, 41, 50, outfit)
  paintHand(gPoseA, 35, 49, skin, 'right')

  paintForearm(gPoseB, 28, 46, 25, 50, outfit)
  paintHand(gPoseB, 20, 49, skin, 'left')
  paintForearm(gPoseB, 48, 46, 40, 52, outfit)
  paintHand(gPoseB, 34, 52, skin, 'right')

  if (animState === 'writing') {
    setPx(gSparks, 17, 49, accent.hi)
    setPx(gSparks, 19, 47, WS.whitePure)
    setPx(gSparks, 16, 51, accent.bright)
    setPx(gSparks, 33, 48, jewel.hi)
    setPx(gSparks, 35, 47, WS.whitePure)
    setPx(gSparks, 32, 50, accent.bright)
    hline(gSparks, 18, 56, 5, accent.glow62)
    hline(gSparks, 34, 56, 5, accent.glow62)
  }

  if (animState === 'thinking') {
    paintForearm(gAction, 28, 46, 32, 39, outfit)
    drawSprite(gAction, 31, 32, MASCOT_SPRITES.ws_15, hm)
    paintForearm(gAction, 48, 46, 46, 50, outfit)
    paintHand(gAction, 42, 49, skin, 'right')
  } else if (animState === 'reading') {
    paintForearm(gAction, 28, 46, 25, 49, outfit)
    paintHand(gAction, 21, 48, skin, 'left')
    paintForearm(gAction, 49, 46, 53, 52, outfit)
    paintHand(gAction, 52, 51, skin, 'right')
  } else if (animState === 'searching') {
    paintForearm(gAction, 28, 46, 24, 51, outfit)
    paintHand(gAction, 19, 50, skin, 'left')
    paintForearm(gAction, 49, 46, 54, 52, outfit)
    paintHand(gAction, 52, 51, skin, 'right')
  } else if (animState === 'running') {
    paintForearm(gAction, 28, 46, 25, 51, outfit)
    paintHand(gAction, 21, 50, skin, 'left')
    paintForearm(gAction, 49, 46, 53, 52, outfit)
    paintHand(gAction, 51, 51, skin, 'right')
  } else if (animState === 'waiting_tool') {
    paintCeramicMug(gAction, 27, 41, accent, skin, outfit, false)
    paintForearm(gAction, 28, 46, 25, 50, outfit)
    paintHand(gAction, 21, 49, skin, 'left')
  } else if (animState === 'coordinating') {
    drawSprite(gHeadphones, 41, 22, MASCOT_SPRITES.ws_16, { o: WS.ink, M: WS.bezelMid, A: accent.bright, w: WS.whitePure, c: accent.bright, W: WS.cyanSoft })
    paintForearm(gAction, 28, 46, 25, 42, outfit)
    drawSprite(gAction, 20, 36, MASCOT_SPRITES.ws_17, hm)
    paintForearm(gAction, 48, 46, 46, 50, outfit)
    paintHand(gAction, 42, 49, skin, 'right')
  } else if (animState === 'reviewing') {
    paintForearm(gAction, 28, 46, 25, 44, outfit)
    drawSprite(gAction, 19, 33, MASCOT_SPRITES.ws_18, {
      o: WS.ink, R: WS.loupeRim, S: WS.loupeShade, g: WS.cyanSoft, W: WS.whitePure, M: WS.loupeWood, H: skin.hi, B: skin.base, c: outfit.cuff
    })
    paintForearm(gAction, 48, 46, 46, 50, outfit)
    paintHand(gAction, 41, 49, skin, 'right')
    hline(gAction, 37, 50, 5, WS.goldBright)
    setPx(gAction, 36, 50, WS.whitePure)
  } else if (animState === 'standby') {
    if (idleVariant === 'phone') {
      paintForearm(gAction, 28, 46, 26, 46, outfit)
      paintForearm(gAction, 48, 46, 38, 46, outfit)
      drawSprite(gAction, 27, 37, MASCOT_SPRITES.ws_19, {
        o: WS.ink, R: WS.phoneRim, W: WS.whitePure, S: WS.phoneShell, s: WS.phoneScreen, p: WS.phonePink, m: WS.phoneMint, l: WS.phoneLav, w: WS.whitePure, B: WS.bezelDark
      })
      drawSprite(gAction, 24, 43, MASCOT_SPRITES.ws_20, hm)
      drawSprite(gAction, 34, 43, MASCOT_SPRITES.ws_21, hm)
    } else if (idleVariant === 'music') {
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
      drawSprite(gHeadphones, 23, 20, MASCOT_SPRITES.ws_22, { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure })
      drawSprite(gHeadphones, 47, 20, MASCOT_SPRITES.ws_23, { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure, a: WS.ink })
      paintForearm(gAction, 28, 46, 25, 50, outfit)
      paintHand(gAction, 21, 49, skin, 'left')
      paintForearm(gAction, 48, 46, 45, 50, outfit)
      paintHand(gAction, 41, 49, skin, 'right')
    } else {
      paintCeramicMug(gAction, 27, 40, accent, skin, outfit, true)
    }
  } else if (animState === 'done' || animState === 'celebrating') {
    paintForearm(gAction, 48, 46, 52, 40, outfit)
    drawSprite(gAction, 48, 29, MASCOT_SPRITES.ws_24, hm)
    paintForearm(gAction, 28, 46, 26, 44, outfit)
    drawSprite(gAction, 22, 40, MASCOT_SPRITES.ws_25, hm)
  } else if (animState === 'blocked') {
    paintForearm(gAction, 28, 46, 25, 45, outfit)
    drawSprite(gAction, 21, 41, MASCOT_SPRITES.ws_26, hm)
    paintForearm(gAction, 48, 46, 50, 45, outfit)
    drawSprite(gAction, 47, 41, MASCOT_SPRITES.ws_27, hm)
  }

  return {
    poseA: compileGridToPaths(gPoseA),
    poseB: compileGridToPaths(gPoseB),
    poseAction: compileGridToPaths(gAction),
    keySparks: compileGridToPaths(gSparks),
    headphonesOverlay: compileGridToPaths(gHeadphones)
  }
}

const buildFxLayers = (animState, idleVariant, accent, jewel, reaction = '') => {
  const gSparkle = createPixelGrid64()
  const gAlert = createPixelGrid64()
  const gCheck = createPixelGrid64()
  const gSteam = createPixelGrid64()
  const gPackets = createPixelGrid64()
  const gNotes = createPixelGrid64()
  const gRadar = createPixelGrid64()

  if (animState === 'thinking') {
    drawSprite(gSparkle, 53, 7, MASCOT_SPRITES.ws_28, { g: accent.bright, G: WS.goldBright, w: WS.whitePure })
    fillRect(gSparkle, 51, 16, 2, 2, accent.hi)
    setPx(gSparkle, 49, 19, WS.whitePure)
    drawSprite(gSparkle, 47, 5, MASCOT_SPRITES.ws_29, { w: WS.whitePure, G: jewel.hi })
  }
  if (animState === 'searching') {
    drawSprite(gRadar, 53, 6, MASCOT_SPRITES.ws_30, { c: WS.cyanSoft, W: WS.whitePure })
  }
  if (animState === 'waiting_tool' || (animState === 'standby' && idleVariant === 'coffee')) {
    drawSprite(gSteam, 28, 29, MASCOT_SPRITES.ws_31, { W: WS.whitePure, S: WS.steamHi, s: WS.steamSoft })
  }
  if (animState === 'coordinating') {
    drawSprite(gPackets, 52, 4, MASCOT_SPRITES.ws_32, { w: WS.whitePure, A: accent.bright })
    setPx(gPackets, 50, 12, accent.hi)
    setPx(gPackets, 48, 14, accent.glow62)
    setPx(gPackets, 53, 13, jewel.hi)
  }
  if (animState === 'standby' && idleVariant === 'music') {
    drawSprite(gNotes, 53, 5, MASCOT_SPRITES.ws_33, { a: accent.bright, w: WS.whitePure })
    drawSprite(gNotes, 19, 6, MASCOT_SPRITES.ws_34, { j: jewel.bright, w: WS.whitePure })
  }
  if (animState === 'reviewing') {
    drawSprite(gCheck, 54, 7, MASCOT_SPRITES.ws_35, { g: WS.emerald, w: WS.emeraldHi, W: WS.whitePure })
  }
  if (animState === 'done' || animState === 'celebrating') {
    drawSprite(gCheck, 53, 4, MASCOT_SPRITES.ws_36, { y: WS.goldBright, W: WS.whitePure, g: WS.goldMid })
    drawSprite(gCheck, 24, 5, MASCOT_SPRITES.ws_37, { y: WS.goldBright, W: WS.whitePure })
    drawSprite(gCheck, 57, 15, MASCOT_SPRITES.ws_38, { g: WS.emerald, W: WS.whitePure })
    setPx(gCheck, 50, 11, WS.goldBright)
    if (animState === 'celebrating') {
      drawSprite(gSparkle, 16, 4, MASCOT_SPRITES.ws_37, { y: WS.violetSoft, W: WS.whitePure })
      setPx(gSparkle, 12, 9, WS.cyanSoft)
      setPx(gSparkle, 28, 3, WS.emeraldHi)
      setPx(gSparkle, 60, 8, WS.goldBright)
    }
  }
  if (animState === 'blocked') {
    drawSprite(gAlert, 50, 16, MASCOT_SPRITES.ws_39, { o: WS.ink, W: WS.sweatHi, m: WS.sweatMid, d: WS.sweatDeep, D: WS.sweatDeep })
    drawSprite(gAlert, 53, 4, MASCOT_SPRITES.ws_40, { o: WS.ink, A: reaction === '402' ? WS.coral : WS.amber })
    setPx(gAlert, 57, 3, WS.coral)
    setPx(gAlert, 52, 12, reaction === '429' ? WS.amberHi : WS.coral)
    setPx(gAlert, 62, 12, reaction === '429' ? WS.amberHi : WS.coral)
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

const buildWorkstationLayers = ({ animState = 'writing', idleVariant = 'coffee', persona = null, pal = null, reaction = '' } = {}) => {
  const { skin, outfit, accent, jewel } = extractColorRamps(persona, pal)
  const ivKey = animState === 'standby' ? (idleVariant === 'phone' || idleVariant === 'music' ? idleVariant : 'coffee') : '-'
  const rxKey = animState === 'blocked' ? String(reaction || '') : ''
  const cacheKey = `${animState}|${ivKey}|${rxKey}|${skin.base}|${outfit.base}|${accent.bright}|${jewel.bright}`
  const cached = _wsLayerCache.get(cacheKey)
  if (cached) return cached

  const backdrop = buildBackdropPaths(accent, animState, rxKey)
  const deskBg = buildDeskAndMonitorShellPaths(accent, animState)
  const { screenContent, screenAnim } = buildMonitorScenePaths(animState, accent, jewel, rxKey)
  const { screenGlow, faceLight } = buildScreenLightPaths(animState, ivKey, accent)
  const keyboardFg = buildKeyboardPaths(accent, animState)
  const { poseA, poseB, poseAction, keySparks, headphonesOverlay } = buildHandsAndProps(animState, ivKey, skin, outfit, accent, jewel)
  const fx = buildFxLayers(animState, ivKey, accent, jewel, rxKey)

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
  return _wsLayerCache.set(cacheKey, layers)
}
