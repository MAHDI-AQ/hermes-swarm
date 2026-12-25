// ── 64x64 HD Pixel-Art Living Mascot System: Palettes, Personas & Sprites ───
// Pure integer pixel art (viewBox="0 0 64 64", shapeRendering="crispEdges").
// Zero Bezier curves, zero #hex literals (100% rgb()/rgba()).

const PX_SIZE = 64
const MASCOT_VIEWBOX = '0 0 64 64'

const MASCOT_STATES = [
  'thinking',
  'writing',
  'reading',
  'searching',
  'running',
  'waiting_tool',
  'coordinating',
  'reviewing',
  'standby',
  'done',
  'celebrating',
  'blocked'
]

const IDLE_VARIANTS = ['coffee', 'phone', 'music']

const clampByte = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v)
const rgb = (c, a) =>
  a != null
    ? `rgba(${clampByte(Math.round(c[0]), 0, 255)},${clampByte(Math.round(c[1]), 0, 255)},${clampByte(Math.round(c[2]), 0, 255)},${a})`
    : `rgb(${clampByte(Math.round(c[0]), 0, 255)},${clampByte(Math.round(c[1]), 0, 255)},${clampByte(Math.round(c[2]), 0, 255)})`
const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
const hi = (c, t, a) => rgb(mix(c, [255, 252, 240], t), a)
const lo = (c, t, a) => rgb(mix(c, [28, 17, 44], t), a)

const CORE_INK = {
  masterInk: 'rgb(28,17,44)',
  softLineInk: 'rgba(50,32,74,0.62)',
  pupilInk: 'rgb(24,16,44)',
  sclera: 'rgb(253,251,255)',
  scleraShade: 'rgb(212,216,238)',
  specPure: 'rgb(255,255,255)',
  specWarm: 'rgb(255,250,236)',
  mouthLine: 'rgb(148,66,90)',
  mouthInner: 'rgb(212,92,120)',
  mouthTongue: 'rgb(246,142,164)'
}

// Unified deduplicated workstation & surface palette (zero duplicate WS table)
const WS = {
  ink: CORE_INK.masterInk,
  softInk: CORE_INK.softLineInk,
  deskTop: 'rgb(22,25,40)',
  deskRim: 'rgb(42,48,74)',
  deskEdge: 'rgb(13,15,26)',
  deskMat: 'rgb(30,35,56)',
  deskMatRim: 'rgb(52,60,92)',
  bezelDark: 'rgb(26,30,48)',
  bezelMid: 'rgb(48,56,86)',
  bezelHi: 'rgb(88,100,142)',
  bezelRim: 'rgb(122,138,178)',
  screenVoid: 'rgb(14,18,32)',
  screenDeep: 'rgb(20,26,46)',
  keyChassis: 'rgb(32,38,60)',
  keyChassisHi: 'rgb(58,68,102)',
  keyCap: 'rgb(76,88,124)',
  keyCapHi: 'rgb(118,132,174)',
  keyCapShade: 'rgb(44,52,80)',
  mouseBody: 'rgb(60,70,102)',
  mouseShade: 'rgb(38,44,68)',
  mouseHi: 'rgb(112,126,170)',
  shirtWhite: 'rgb(246,248,255)',
  shirtShade: 'rgb(210,218,240)',
  goldBright: 'rgb(255,218,104)',
  goldMid: 'rgb(242,182,66)',
  goldShade: 'rgb(192,132,42)',
  emerald: 'rgb(64,226,156)',
  emeraldHi: 'rgb(164,252,214)',
  emeraldDark: 'rgb(34,154,108)',
  amber: 'rgb(250,176,56)',
  amberHi: 'rgb(255,230,148)',
  coral: 'rgb(246,88,108)',
  coralDark: 'rgb(168,42,64)',
  cyanSoft: 'rgb(114,230,255)',
  cyanDeep: 'rgb(46,136,184)',
  violetSoft: 'rgb(194,148,255)',
  violetDeep: 'rgb(112,72,186)',
  whitePure: 'rgb(255,255,255)',
  whiteSoft: 'rgb(232,240,255)',
  ceramicHi: 'rgb(254,254,255)',
  ceramicMug: 'rgb(244,244,252)',
  ceramicShade: 'rgb(192,198,224)',
  coffeeRich: 'rgb(104,60,44)',
  coffeeCrema: 'rgb(168,112,78)',
  steamHi: 'rgba(244,250,255,0.82)',
  steamSoft: 'rgba(210,232,255,0.46)',
  phoneShell: 'rgb(40,44,70)',
  phoneRim: 'rgb(96,108,148)',
  phoneScreen: 'rgb(218,240,255)',
  phonePink: 'rgb(252,172,214)',
  phoneMint: 'rgb(142,242,208)',
  phoneLav: 'rgb(196,174,255)',
  phoneGlow: 'rgba(182,226,255,0.34)',
  phoneGlowSoft: 'rgba(222,196,255,0.18)',
  sweatHi: 'rgb(236,252,255)',
  sweatMid: 'rgb(116,208,255)',
  sweatDeep: 'rgb(56,128,214)',
  loupeRim: 'rgb(172,188,218)',
  loupeShade: 'rgb(88,100,136)',
  loupeWood: 'rgb(122,74,56)',
  cardBgTop: 'rgb(22,20,38)',
  cardBgMid: 'rgb(17,19,33)',
  wallShelf: 'rgb(34,36,58)'
}

const mkSkin = (label, a, b, c, d, e, f, g, k) => ({
  label,
  highlight: `rgb(${a})`,
  base: `rgb(${b})`,
  softShade: `rgb(${c})`,
  deepContour: `rgb(${d})`,
  blush: `rgb(${e})`,
  blushWarm: `rgb(${f})`,
  selOut: `rgb(${g})`,
  freckle: `rgb(${k})`
})

const SKIN_TONES = {
  porcelain: mkSkin('Porcelain Ivory', '255,248,243', '255,236,226', '240,200,192', '214,156,158', '253,196,202', '251,164,180', '68,38,62', '220,174,172'),
  warm_peach: mkSkin('Warm Studio Peach', '255,244,232', '252,224,204', '236,184,162', '206,136,124', '250,184,178', '246,152,158', '76,38,52', '214,156,142'),
  golden_honey: mkSkin('Golden Sunlit Honey', '252,232,202', '242,202,158', '220,162,118', '184,116,84', '243,170,142', '239,140,124', '78,38,44', '192,134,104'),
  olive_tan: mkSkin('Warm Olive Tan', '242,218,188', '222,186,144', '192,146,110', '154,102,78', '223,154,132', '219,128,118', '72,38,44', '168,122,94'),
  caramel_bronze: mkSkin('Warm Caramel Bronze', '224,180,144', '196,142,102', '162,102,74', '122,66,54', '204,122,108', '202,102,102', '62,28,38', '138,84,66'),
  deep_espresso: mkSkin('Luminous Deep Espresso', '168,118,90', '128,80,58', '96,52,44', '64,32,36', '154,78,80', '172,72,86', '40,18,28', '96,54,48')
}

const mkHair = (s, hiC, b, sh, ds, so) => ({
  shineBand: `rgb(${s})`,
  highlight: `rgb(${hiC})`,
  base: `rgb(${b})`,
  shadow: `rgb(${sh})`,
  deepShadow: `rgb(${ds})`,
  selOut: `rgb(${so})`
})

const HAIR_RAMPS = {
  midnight_indigo: mkHair('142,162,244', '92,102,178', '56,58,116', '38,34,78', '26,20,54', '18,12,38'),
  royal_gold: mkHair('255,246,188', '255,222,126', '242,188,82', '202,134,54', '146,84,44', '92,46,34'),
  orchid_violet: mkHair('242,228,255', '218,194,252', '178,136,238', '126,84,196', '82,48,144', '48,26,92'),
  electric_cyan: mkHair('214,252,255', '142,234,255', '74,196,238', '44,136,194', '28,88,146', '18,52,98'),
  sakura_rose: mkHair('255,228,242', '254,182,216', '242,134,186', '198,84,148', '142,48,106', '86,26,68'),
  mint_emerald: mkHair('220,255,240', '144,242,198', '82,214,162', '44,154,118', '28,104,88', '18,62,56'),
  cobalt_blue: mkHair('208,234,255', '146,192,250', '96,144,234', '58,92,184', '38,58,132', '24,36,86'),
  copper_ginger: mkHair('255,234,198', '254,194,136', '236,138,82', '184,86,56', '132,52,44', '78,28,32'),
  crimson_berry: mkHair('255,214,224', '250,136,158', '224,78,108', '168,44,82', '112,26,62', '68,16,42'),
  warm_chestnut: mkHair('236,198,170', '194,136,104', '144,88,66', '104,54,48', '72,32,38', '44,18,28'),
  silver_frost: mkHair('252,254,255', '226,232,248', '182,192,222', '124,132,174', '82,86,132', '48,48,84'),
  sunlit_amber: mkHair('255,250,206', '254,228,128', '244,192,72', '196,132,44', '142,84,36', '88,46,26'),
  teal_lagoon: mkHair('214,254,250', '138,240,230', '74,202,196', '42,142,146', '26,92,106', '16,54,68'),
  plum_ebony: mkHair('154,126,184', '104,76,136', '66,44,94', '44,28,68', '30,18,50', '20,10,36')
}

const mkRole = (hairstyle, hairRamp, wardrobe, outfitRgb, accentRgb, jewelRgb, accessory, skinTone, faceStyle, alias = '') => ({
  hairstyle,
  hairRamp,
  wardrobe,
  outfitRgb,
  accentRgb,
  jewelRgb,
  accessory,
  skinTone,
  faceStyle,
  alias
})

const ROLE_PERSONAS = {
  coordinator: mkRole('hime_cut', 'midnight_indigo', 'coord_blazer', [182, 114, 42], [255, 194, 66], [244, 78, 118], 'crown', 'porcelain', 'bright_anime', 'orchestrator'),
  primary: mkRole('half_up_ribbon', 'orchid_violet', 'coord_blazer', [116, 78, 196], [186, 128, 255], [116, 236, 255], 'star_halo', 'warm_peach', 'bright_anime', 'owner|authority'),
  lead: mkRole('high_ponytail', 'cobalt_blue', 'rolled_vest_shirt', [52, 118, 196], [88, 194, 255], [255, 220, 98], 'captain_star', 'golden_honey', 'lively_wink', 'supervisor|sub coordinator|pod lead'),
  architect: mkRole('shoulder_waves', 'cobalt_blue', 'rolled_vest_shirt', [58, 86, 178], [104, 164, 255], [255, 212, 108], 'thin_glasses', 'olive_tan', 'cool_sharp', '(?<!release )manager'),
  strategist: mkRole('side_braid', 'orchid_violet', 'tactical_trench', [92, 62, 168], [164, 120, 252], [252, 206, 94], 'chess_pin', 'caramel_bronze', 'cool_sharp', 'strategy'),
  planner: mkRole('wavy_bob', 'copper_ginger', 'cozy_cardigan', [212, 108, 68], [255, 152, 92], [255, 238, 142], 'dual_clips', 'warm_peach', 'cozy_gentle', 'plan|roadmap|pm'),
  coder: mkRole('twin_tails', 'electric_cyan', 'cyber_hoodie', [38, 134, 192], [52, 214, 255], [164, 255, 250], 'code_clip', 'porcelain', 'lively_wink', 'builder|developer|engineer|worker'),
  designer: mkRole('studio_bun', 'sakura_rose', 'knit_beret_sweater', [206, 74, 142], [255, 118, 196], [255, 226, 132], 'beret_stylus', 'golden_honey', 'bright_anime', 'design\\w*|ui|ux(?! critic)|pixel|artist'),
  documenter: mkRole('side_braid', 'silver_frost', 'cozy_cardigan', [122, 92, 182], [182, 146, 252], [248, 234, 196], 'quill_pin', 'deep_espresso', 'cozy_gentle', 'docs?|readme|writer'),
  verifier: mkRole('wavy_bob', 'mint_emerald', 'rolled_vest_shirt', [42, 150, 112], [68, 228, 156], [244, 255, 206], 'check_glasses', 'warm_peach', 'cool_sharp', 'verify|tester|qa|review\\w*|fact checker'),
  auditor: mkRole('wavy_bob', 'silver_frost', 'tactical_trench', [74, 84, 148], [134, 150, 252], [252, 196, 94], 'rect_glasses', 'olive_tan', 'cool_sharp', 'audit|forensics|inspector|skeptic|a11y'),
  breaker: mkRole('wolf_cut', 'crimson_berry', 'street_bomber', [184, 42, 68], [255, 76, 98], [255, 196, 86], 'cyber_horns', 'caramel_bronze', 'lively_wink', 'fuzzer|red team|adversarial'),
  debugger: mkRole('pixie_ahoge', 'mint_emerald', 'ops_tech_vest', [92, 152, 44], [148, 236, 74], [255, 204, 82], 'loupe_clip', 'porcelain', 'cool_sharp', 'debug\\w*|triage|bisect|bug'),
  security: mkRole('wolf_cut', 'plum_ebony', 'tactical_trench', [48, 96, 122], [82, 196, 220], [238, 78, 104], 'visor_shield', 'deep_espresso', 'cool_sharp', 'sec|infosec|appsec|secops|guard'),
  perf: mkRole('pixie_ahoge', 'sunlit_amber', 'street_bomber', [196, 142, 28], [255, 220, 62], [116, 246, 255], 'bolt_pins', 'golden_honey', 'lively_wink', 'performance|bench\\w*|profil\\w*|optim\\w*'),
  devops: mkRole('studio_bun', 'teal_lagoon', 'ops_tech_vest', [42, 114, 134], [68, 192, 212], [248, 146, 62], 'aviator_goggles', 'olive_tan', 'bright_anime', 'sre|infra|ci|cd|deploy\\w*|release'),
  researcher: mkRole('half_up_ribbon', 'teal_lagoon', 'lab_turtleneck', [44, 144, 138], [76, 230, 220], [255, 226, 128], 'scholar_glasses', 'porcelain', 'cozy_gentle', 'research\\w*|investigator|scout|explorer'),
  librarian: mkRole('studio_bun', 'warm_chestnut', 'cozy_cardigan', [142, 78, 134], [218, 134, 202], [244, 214, 132], 'round_glasses', 'caramel_bronze', 'cozy_gentle', 'curator|archivist'),
  briefer: mkRole('wavy_bob', 'electric_cyan', 'coord_blazer', [58, 126, 188], [104, 204, 255], [255, 220, 124], 'comms_ear', 'warm_peach', 'bright_anime', 'brief'),
  analyst: mkRole('shoulder_waves', 'midnight_indigo', 'lab_turtleneck', [46, 122, 176], [86, 204, 255], [255, 218, 96], 'hud_glasses', 'deep_espresso', 'cool_sharp', 'analytics|data|metrics'),
  secretary: mkRole('half_up_ribbon', 'sakura_rose', 'cozy_cardigan', [192, 82, 138], [248, 138, 196], [255, 236, 188], 'satin_bow', 'porcelain', 'cozy_gentle', 'scribe|minutes'),
  chore: mkRole('pixie_ahoge', 'warm_chestnut', 'studio_tee_phones', [62, 152, 102], [106, 228, 148], [255, 242, 138], 'leaf_pin', 'golden_honey', 'cozy_gentle', 'janitor|hygiene|cleanup|steward'),
  editor: mkRole('shoulder_waves', 'crimson_berry', 'knit_beret_sweater', [156, 56, 98], [232, 106, 152], [255, 206, 94], 'pen_accent', 'olive_tan', 'cool_sharp', 'edit\\w*|copywriter|copy|proofread\\w*'),
  critic: mkRole('hime_cut', 'plum_ebony', 'tactical_trench', [178, 52, 74], [248, 104, 124], [236, 244, 255], 'cat_glasses', 'warm_peach', 'cool_sharp', 'critique|ux critic'),
  synthesizer: mkRole('twin_tails', 'orchid_violet', 'studio_tee_phones', [138, 74, 194], [196, 118, 255], [108, 238, 242], 'prism_rings', 'deep_espresso', 'bright_anime', 'synth\\w*|distill\\w*|summar\\w*'),
  refinery: mkRole('high_ponytail', 'copper_ginger', 'ops_tech_vest', [192, 98, 44], [255, 148, 62], [116, 238, 255], 'foundry_goggles', 'caramel_bronze', 'lively_wink', 'merge|integrat\\w*')
}

const CODER_PERSONAS = [
  { id: 'coder_0_cyan_twin', ...mkRole('twin_tails', 'electric_cyan', 'cyber_hoodie', [38, 134, 192], [52, 214, 255], [164, 255, 250], 'code_clip', 'porcelain', 'lively_wink') },
  { id: 'coder_1_chestnut_ponytail', ...mkRole('high_ponytail', 'warm_chestnut', 'street_bomber', [68, 118, 176], [96, 204, 255], [255, 210, 96], 'dual_clips', 'caramel_bronze', 'bright_anime') },
  { id: 'coder_2_indigo_wolf', ...mkRole('wolf_cut', 'midnight_indigo', 'ops_tech_vest', [52, 92, 158], [78, 224, 218], [255, 176, 92], 'thin_glasses', 'olive_tan', 'cool_sharp') },
  { id: 'coder_3_ginger_pixie', ...mkRole('pixie_ahoge', 'copper_ginger', 'studio_tee_phones', [48, 144, 132], [116, 240, 186], [255, 222, 108], 'comms_ear', 'warm_peach', 'cozy_gentle') },
  { id: 'coder_4_ebony_bun', ...mkRole('studio_bun', 'plum_ebony', 'rolled_vest_shirt', [72, 94, 174], [132, 188, 255], [255, 204, 116], 'hud_glasses', 'deep_espresso', 'cool_sharp') },
  { id: 'coder_5_silver_bob', ...mkRole('wavy_bob', 'silver_frost', 'cozy_cardigan', [56, 128, 162], [108, 226, 255], [248, 144, 196], 'round_glasses', 'golden_honey', 'cozy_gentle') },
  { id: 'coder_6_teal_waves', ...mkRole('shoulder_waves', 'teal_lagoon', 'tactical_trench', [42, 108, 148], [84, 234, 214], [255, 214, 96], 'visor_shield', 'warm_peach', 'bright_anime') },
  { id: 'coder_7_violet_braid', ...mkRole('side_braid', 'orchid_violet', 'knit_beret_sweater', [86, 74, 172], [174, 142, 255], [114, 236, 255], 'bolt_pins', 'deep_espresso', 'lively_wink') }
]

const CODER_SLOT_HINTS = {
  backend: 1,
  engine: 2,
  'frontend-core': 0,
  'frontend-panels': 3,
  bootstrap: 4,
  cli: 5,
  api: 6,
  ui: 7
}

const MASCOT_ROLES = Object.keys(ROLE_PERSONAS)

const ROLE_MATCHERS = MASCOT_ROLES.filter(r => ROLE_PERSONAS[r].alias).map(r => [
  r,
  new RegExp(`\\b(${r === 'coordinator' ? '(?<!sub )coordinator' : r}|${ROLE_PERSONAS[r].alias})\\b`)
])

const hashSeed = str => {
  const s = String(str || 'hermes')
  let hv = 2166136261
  for (let i = 0; i < s.length; i++) {
    hv ^= s.charCodeAt(i)
    hv = Math.imul(hv, 16777619)
  }
  return hv >>> 0
}

const normalizeAvatarRole = (explicit, roleProfile, name) => {
  const r = String(explicit || '')
    .toLowerCase()
    .trim()
    .replace(/[_-]+/g, ' ')
  if (ROLE_PERSONAS[r]) return r
  const combined = `${r} ${roleProfile || ''} ${name || ''}`.toLowerCase().replace(/[_-]+/g, ' ')
  for (const [k, re] of ROLE_MATCHERS) {
    if (re.test(combined)) return k
  }
  return 'coder'
}

const _PERSONA_INPUT_CACHE_CAP = 512
const _PAL_CACHE_CAP = 256
const _personaByVariant = new Map()
const _personaByInput = new Map()
const _palCache = new Map()

const _lruGet = (map, key) => {
  if (!map.has(key)) return undefined
  const val = map.get(key)
  map.delete(key)
  map.set(key, val)
  return val
}

const _lruSet = (map, key, val, cap) => {
  if (map.has(key)) map.delete(key)
  else if (map.size >= cap) {
    const oldest = map.keys().next().value
    if (oldest !== undefined) map.delete(oldest)
  }
  map.set(key, val)
  return val
}

const getMemberPersona = (role = 'coder', memberName = '', sessionId = '') => {
  const inputKey = `${role == null ? '' : String(role)}\u0000${memberName == null ? '' : String(memberName)}\u0000${sessionId == null ? '' : String(sessionId)}`
  const cachedInput = _lruGet(_personaByInput, inputKey)
  if (cachedInput) return cachedInput

  const norm = normalizeAvatarRole(role, '', memberName)
  const cleanName = String(memberName || '').toLowerCase().replace(/^@+/, '').trim()
  const seedKey = cleanName || String(sessionId || '').trim()
  let spec = ROLE_PERSONAS[norm] || ROLE_PERSONAS.coder
  let variantId = norm

  if (norm === 'coder' && seedKey && seedKey !== 'coder') {
    const hinted = CODER_SLOT_HINTS[cleanName]
    const idx = hinted !== undefined ? hinted : hashSeed(seedKey) % CODER_PERSONAS.length
    spec = CODER_PERSONAS[idx]
    variantId = spec.id
  }

  let persona = _personaByVariant.get(variantId)
  if (!persona) {
    const skin = SKIN_TONES[spec.skinTone] || SKIN_TONES.porcelain
    const hair = HAIR_RAMPS[spec.hairRamp] || HAIR_RAMPS.electric_cyan
    const wardrobe = spec.wardrobe
    const outfit = rgb(spec.outfitRgb)
    const outfitHi = hi(spec.outfitRgb, 0.3)
    const outfitLo = lo(spec.outfitRgb, 0.34)
    const outfitDeep = lo(spec.outfitRgb, 0.54)
    const sleeve =
      wardrobe === 'lab_turtleneck' || wardrobe === 'rolled_vest_shirt'
        ? WS.shirtWhite
        : wardrobe === 'ops_tech_vest'
          ? rgb(spec.accentRgb)
          : wardrobe === 'street_bomber'
            ? outfitDeep
            : outfit
    const cuff =
      wardrobe === 'lab_turtleneck' || wardrobe === 'rolled_vest_shirt'
        ? WS.shirtShade
        : wardrobe === 'ops_tech_vest'
          ? hi(spec.accentRgb, 0.35)
          : outfitHi

    persona = Object.freeze({
      role: norm,
      variantId,
      hairstyle: spec.hairstyle,
      hairRamp: spec.hairRamp,
      wardrobe,
      accessory: spec.accessory,
      skinTone: spec.skinTone,
      faceStyle: spec.faceStyle,
      skin,
      hair,
      wardrobeRamp: Object.freeze({ base: outfit, hi: outfitHi, lo: outfitLo, deep: outfitDeep, sleeve, cuff }),
      outfitRgb: spec.outfitRgb,
      accentRgb: spec.accentRgb,
      jewelRgb: spec.jewelRgb
    })
    _personaByVariant.set(variantId, persona)
  }

  return _lruSet(_personaByInput, inputKey, persona, _PERSONA_INPUT_CACHE_CAP)
}

const getAvatarPalette = (role = 'coder', memberNameOrPersona = '', sessionId = '') => {
  const persona =
    memberNameOrPersona && typeof memberNameOrPersona === 'object' && memberNameOrPersona.skin && memberNameOrPersona.hair
      ? memberNameOrPersona
      : getMemberPersona(role, typeof memberNameOrPersona === 'string' ? memberNameOrPersona : '', sessionId)
  const variantKey = persona.variantId || persona.role || 'coder'
  const cached = _lruGet(_palCache, variantKey)
  if (cached && _personaByVariant.get(variantKey) === persona) return cached
  const { outfitRgb, accentRgb, jewelRgb, skin, hair, wardrobeRamp } = persona
  const pal = Object.freeze({
    bg: rgb(accentRgb, 0.15),
    bd: rgb(accentRgb, 0.42),
    aura: rgb(accentRgb, 0.3),
    fg: rgb(accentRgb),
    skin,
    hair,
    wardrobe: wardrobeRamp,
    outfit: wardrobeRamp.base,
    outfitHi: wardrobeRamp.hi,
    outfitLo: wardrobeRamp.lo,
    outfitDeep: wardrobeRamp.deep,
    sleeve: wardrobeRamp.sleeve,
    cuff: wardrobeRamp.cuff,
    accent: rgb(accentRgb),
    accentHi: hi(accentRgb, 0.48),
    accentSoft: rgb(accentRgb, 0.22),
    accentGlow: rgb(accentRgb, 0.44),
    accentLo: lo(accentRgb, 0.34),
    eyeTop: lo(accentRgb, 0.5),
    eyeMid: rgb(accentRgb),
    eyeBot: hi(accentRgb, 0.64),
    eyeRim: lo(accentRgb, 0.68),
    jewel: rgb(jewelRgb),
    jewelHi: hi(jewelRgb, 0.56),
    jewelLo: lo(jewelRgb, 0.36)
  })
  return _lruSet(_palCache, variantKey, pal, _PAL_CACHE_CAP)
}

const resolveIdleVariant = (seed = '', role = 'coder', explicit = '') => {
  const ex = String(explicit || '').toLowerCase().trim()
  if (IDLE_VARIANTS.includes(ex)) return ex
  return IDLE_VARIANTS[hashSeed(`${role}:${seed}`) % IDLE_VARIANTS.length]
}

const resolveMascotReaction = ({ reaction = '', state = '', activityKind = '', breakerCategory = '' } = {}) => {
  const combined = `${reaction} ${breakerCategory} ${state} ${activityKind}`.toLowerCase()
  if (
    combined.includes('402') ||
    combined.includes('401') ||
    combined.includes('403') ||
    combined.includes('billing') ||
    combined.includes('quota')
  ) {
    return '402'
  }
  if (
    combined.includes('429') ||
    combined.includes('529') ||
    combined.includes('rate') ||
    combined.includes('transient') ||
    combined.includes('capacity')
  ) {
    return '429'
  }
  if (combined.includes('conflict') || combined.includes('merge')) {
    return 'conflict'
  }
  if (combined.includes('error') || combined.includes('failed') || combined.includes('refused')) {
    return 'error'
  }
  return ''
}

const resolveAvatarAnimState = ({ state = '', phase = '', activityKind = '', role = '', retired = false, reaction = '' } = {}) => {
  if (retired) return 'done'
  const st = String(state || '').toLowerCase().trim()
  const ph = String(phase || '').toLowerCase().trim()
  const ak = String(activityKind || '').toLowerCase().trim()
  if (ak === 'celebrating' || st === 'celebrating' || ph === 'celebrating') return 'celebrating'
  if (resolveMascotReaction({ reaction, state: st, activityKind: ak })) return 'blocked'
  if (['done', 'dormant', 'completed', 'integrated', 'retired', 'departed', 'closed', 'shipped'].includes(st) || ak === 'done') return 'done'
  if (['blocked', 'failed', 'error', 'refused', 'waiting_escalation', 'attention'].includes(st) || ak === 'blocked') return 'blocked'
  if (MASCOT_STATES.includes(ak)) return ak
  if (MASCOT_STATES.includes(st)) return st
  if (ak === 'think' || ph === 'thinking' || ph === 'reasoning') return 'thinking'
  if (ak === 'edit' || ak === 'write' || ph === 'streaming') return 'writing'
  if (ak === 'read') return 'reading'
  if (ak === 'search') return 'searching'
  if (ak === 'run' || ak === 'tool' || ph === 'tool_running') return 'running'
  if (ak === 'coord' || ak === 'coordinate') return 'coordinating'
  if (ak === 'review' || st === 'review') return 'reviewing'
  if (ak === 'wait' || ph === 'awaiting_tool' || st === 'paused') return 'waiting_tool'
  if (['active', 'working', 'running', 'dispatched'].includes(st)) {
    const r = normalizeAvatarRole(role)
    if (r === 'coordinator' || r === 'lead' || r === 'primary') return 'coordinating'
    if (r === 'verifier' || r === 'auditor' || r === 'critic') return 'reviewing'
    if (r === 'researcher' || r === 'analyst' || r === 'librarian') return 'searching'
    if (r === 'planner' || r === 'architect' || r === 'strategist') return 'thinking'
    if (r === 'debugger' || r === 'devops' || r === 'perf') return 'running'
    return 'writing'
  }
  if (['idle', 'waiting', 'parked', 'standby', 'queued', 'pending', 'stopped'].includes(st)) return 'standby'
  return 'standby'
}

const parseRgbTuple = (str, fallback = [96, 196, 255]) => {
  if (Array.isArray(str) && str.length >= 3) return [str[0] | 0, str[1] | 0, str[2] | 0]
  const m = String(str || '').match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i)
  if (!m) return fallback
  return [+m[1], +m[2], +m[3]]
}

const STATE_EXPR = {
  thinking: { eyes: 'open', gaze: [1, 0], brow: 'curious', mouth: 'curious', blush: 'soft' },
  writing: { eyes: 'open', gaze: [-1, 0], brow: 'focused', mouth: 'focused', blush: 'soft' },
  reading: { eyes: 'open', gaze: [-1, 0], brow: 'curious', mouth: 'focused', blush: 'soft' },
  searching: { eyes: 'open', gaze: [-1, 0], brow: 'focused', mouth: 'curious', blush: 'soft' },
  running: { eyes: 'open', gaze: [-1, 0], brow: 'focused', mouth: 'cheerful', blush: 'soft' },
  waiting_tool: { eyes: 'open', gaze: [0, 0], brow: 'cheerful', mouth: 'sipping', blush: 'soft' },
  coordinating: { eyes: 'open', gaze: [0, 0], brow: 'cheerful', mouth: 'cheerful', blush: 'warm' },
  reviewing: { eyes: 'squint', gaze: [-1, 0], brow: 'skeptical', mouth: 'reviewing', blush: 'soft' },
  standby: { eyes: 'open', gaze: [0, 0], brow: 'cheerful', mouth: 'cheerful', blush: 'soft' },
  done: { eyes: 'happy', gaze: [0, 0], brow: 'triumphant', mouth: 'triumphant', blush: 'warm' },
  celebrating: { eyes: 'happy', gaze: [0, 0], brow: 'triumphant', mouth: 'triumphant', blush: 'warm' },
  blocked: { eyes: 'wide', gaze: [0, 0], brow: 'alert', mouth: 'surprised', blush: 'soft' }
}

const MASCOT_SPRITES = {
  ch_01: ['oddddo', 'osddso', 'osppso', 'opppso', 'opppso', '.pppp.'],
  ch_02: ['soo.', 'pdpo', 'pspo', 'pdpo', 'soo.'],
  ch_03: ['O....O', '.OOOO.'],
  ch_04: ['O.....OO', '.OOOOO..'],
  ch_05: ['..OO..', '.O..O.', 'O....O'],
  ch_06: ['..OOO..', '.O...O.', 'O.....O'],
  ch_07: ['OOOOOO', 'W1PBTW', '.WBBW.'],
  ch_08: ['OOOOOOO.', 'WW1PBMWO', '.WWBBW..'],
  ch_09: ['..OO..', '.OWWO.', 'OW1PWO', 'OWMPWO', 'OWBBWO', '.OWWO.', '..aa..'],
  ch_10: ['..OOO..', '.OWWWO.', 'OWW1PWO', 'OWWMPWO', 'OWWBBWO', '.OWWWO.', '..aaa..'],
  ch_11: ['LWWL', 'LTTL', '.LL.'],
  ch_12: ['L...L', '.LLL.'],
  ch_13: ['.LL.', 'L..L'],
  ch_14: ['LL', 'TT'],
  ch_15: ['.L.', 'LIL', '.L.'],
  ch_16: ['...L', 'LLL.'],
  ch_17: ['LLL'],
  ch_18: ['..OO..', '.OAAO.', 'OAaaAO', 'OajaaO', '.OaaO.', '..OaaO', '...OaO'],
  ch_19: ['...oooo....', '..ohhhho...', '.OahSSbbo..', 'OajabShbbo.', '.Oaaobhbbo.', '..OO.obbbho', '.....obbbho', '.....obbbho', '.....odbbho', '.....odbbho', '.....odbbbo', '.....oddbbo', '....ooddbbo', '....odddbbo', '....odddbo.', '....oDddbo.', '...ooDdbo..', '...oDDbo...', '...oDdo....', '..ooDo.....', '..ooo......'],
  ch_20: ['...OO..', '..OaaO.', '.obhbo.', 'obShbo.', 'obbddo.', 'obbddo.', 'obbddo.', 'obbddo.', 'obbddo.', 'odbddo.', 'odbddo.', 'oDbddo.', 'oDbddo.', '.oDddo.', '.oDdo..', '..ooo..'],
  ch_21: ['.OO.......', 'OajO......', 'OaaOo.....', '.OOobbo...', '...obhbo..', '...obShbo.', '...obbhhbo', '...obbShbo', '...obbbhbo', '...obbbhbo', '...odbbbbo', '...odbbbbo', '...odddbbo', '...oDddbbo', '...oDddbo.', '...oDDdbo.', '..ooDDbo..', '..oDDoo...', '..ooo.....'],
  ch_22: ['....ooooo...O..', '..oohhhhho.OjO.', '.ohSSbbbhhOjO..', '.ohbbbbbhhjO...', 'obbbbbbddjO....', 'obbbdddddO.....', 'ojbdddddo......', 'jOoooooo.......'],
  ch_23: ['oo.', 'obo', '.oo'],
  ch_24: ['.oo', 'obo', 'oo.'],
  ch_25: ['.ooooo.', 'ohhbddo', 'obbhbdo', 'oddbhho', 'odbhhbo', 'ohhbddo', 'obbhbdo', 'oddbhho', 'odbhhbo', 'ohhbddo', '.OaaaO.', '..OajO.', '.OaooaO', '..obbo.', '...oo..'],
  ch_26: ['...ooo', '..obbo', '.obdbo', 'obddo.', '.ooDo.', '..obbo', '.obdo.', '..oo..'],
  ch_27: ['ooo...', 'obbo..', 'obhbo.', '.obhbo', '.odboo', 'obhbo.', '.odbo.', '..oo..'],
  ch_28: ['....oooo.', '..oohhhho', '.ohSShoo.', '.ohho....', 'obho.....', 'obbo.....', '.oo......'],
  ch_29: ['obbbbdbbbbbdbbbbbbdbbbbo', 'obbb.dbbbb.dbbbbb.dbbbbo', 'obb..oobb..oobbb..oobbbo'],
  ch_30: ['obbbhbbbbbbbbbhbbbbbbbbo', 'obbb..bbbbhbb..hbbbbbbbo', 'obb....oo..bb....ooobbbo', 'ob.........o.........obo'],
  ch_31: ['obbo', 'obbo', 'obdo', 'obdo', '.odo', '.odo', '..oo'],
  ch_32: ['obho', 'obho', 'obho', 'obbo', 'obbo', 'odbo', '.odo', '..oo'],
  ch_33: ['obbhbbhbbhbbhbbhbbhbbbbo', 'obb.bb.bb..bb.bb.bb.bbbo', 'ob..o..b....b..o..b..bbo', 'o......o....o.....o...oo'],
  ch_34: ['obbo', 'obdo', 'obdo', '.obo', '.odo', '..oo'],
  ch_35: ['obho', 'obho', 'obbo', 'obbo', 'odbo', '.oo.'],
  ch_36: ['obho', 'obbo', 'odbo', '.oo.'],
  ch_37: ['obbbhbbbbdbbbhbbbbdbbbbo', 'obbb.bbb.dbbb.bbb.dbbbbo', 'obb..oob..obb..oo..obbbo', 'ob.........o.........obo'],
  ch_38: ['obbo', 'obbo', 'obdo', 'obdo', 'obdo', '.odo', '.odo', '..oo'],
  ch_39: ['obho', 'obho', 'obho', 'obbo', 'obbo', 'odbo', 'odbo', '.oo.'],
  ch_40: ['..OOOOOOOOOOOOO..', '.OUUUUUUUUUUUUUO.', 'OUUvvvvvvvvvvvUUO', '.OOUUUUUUUUUUUOO.', '...OwwOOOOOwwO...', '...OwO.....OwO...', '...OwO.....OwO...', '...OaO.....OaO...'],
  ch_41: ['O.OwwwwwwwO.O', '.OWwwOawOwwWO', '..OWwaaaawWO.', '...OwwjwwO...', '...OvwwwvO...', '....OwwwO....', '....OvwwO....', '.....OwO.....'],
  ch_42: ['OvvvvvvvvvvvO', 'OAAAAAAAAAAAO', '.OvvvvvvvvvO.', '......j......', '......j......', '......j......', '......j......', '......j......'],
  ch_43: ['.OOOOOOOOO.', '.OVVVVVVVO.', 'OWOVVVVVOWO', 'OWOVVVVVOWO', '.OWOVVVOWO.', '.OWOVVVOWO.', '..OOVVVOO..', '..OOVVVOO..'],
  ch_44: ['.OOOOOOOOOOOOO.', 'OUUUUUUUUUUUUUO', '.OjjjjjjjjjjjO.', '..OOOOOOOOOOO..'],
  ch_45: ['OaaO.......OaaO', 'OajO.......OajO', 'OaaODDDDDDDOaaO', '.OO..OOOOO..OO.'],
  ch_46: ['OwwwwwwwO', '.OwwawwO.', '..OwawO..', '...OaO...', '....j....', '....u....', '....j....'],
  ch_47: ['OUUODDDDDOUUO', 'OUUUDDDDDUUUO', '.OUUODDDDUUO.', '..OUUODDUUO..', '...OOjOOjOO..', '.....uOOu....'],
  ch_48: ['.fffff.', 'fw....f', 'f.....f', 'f.....f', 'f.....f', '.fffff.'],
  ch_49: ['.ffffff.', 'fw.....f', 'f......f', 'f......f', 'f......f', '.ffffff.'],
  ch_50: ['fffffff', 'fw....f', 'f.....f', 'f.....f', '.fffff.'],
  ch_51: ['ffffffff', 'fw.....f', 'f......f', 'f......f', '.ffffff.'],
  ch_54: ['.....O.....', '.O..OgO..O.', 'OgO.OgO.OgO', 'OggOgggOggO', 'OggGgjgGggO', 'OGGGGGGGGGO', '.OOOOOOOOO.'],
  ch_55: ['...O...', '..OjO..', '.OjJjO.', 'OjjJjjO', '.OjJjO.', '..OjO..', '...O...'],
  ch_56: ['..O..', '.OjO.', 'OjjjO', '.OjO.', 'O...O'],
  ch_57: ['O.O.O', 'OjOjO', 'OjjjO', 'OaaaO', '.OOO.'],
  ch_58: ['OAAAAAO', 'ODjDjDO', 'OAAAAAO'],
  ch_59: ['......O.......', '...OOOOOOO....', '.OOuuuuuuOO...', 'OuuUuuuuuuuO..', 'OuuuuuuuuuuOO.', '.OOOOOOOOOO...'],
  ch_60: ['...OO', '..Ojj', '.OjaO', 'OjaO.', 'OO...'],
  ch_61: ['.OOO.', 'OeeeO', 'OeweO', 'OeeeO', '.OOO.'],
  ch_62: ['.OO.', 'OaaO', 'OjaO', '.OaO', '..OO'],
  ch_63: ['.OO.', 'OaaO', 'OajO', 'OaO.', 'OO..'],
  ch_64: ['.OOO.', 'OjlJO', 'OlllO', 'OjjjO', '.OOO.'],
  ch_65: ['OOO', 'OjO', '.O.'],
  ch_66: ['..OO', '.OjO', 'OjjO', '.OjO', 'OO..'],
  ch_67: ['.OO', 'OAO', '.O.'],
  ch_68: ['.OOOOO...OOOOO.', 'ODwjjDO.ODwjjDO', 'ODjjjDODODjjjDO', 'ODjjjDO.ODjjjDO', '.OOOOO...OOOOO.'],
  ch_69: ['.......OO', '......ODAO', '.....R.OO', 'cRRRR....'],
  ch_70: ['OO..OO', 'OaOOaO', 'OajjaO', 'OAOOAO', 'OO..OO'],
  ch_71: ['..OOO', '.OAAO', 'OjAO.', '.OO..'],
  ch_72: ['...OO', '..OjO', '.OjO.', 'OjO..', 'OO...'],
  ch_73: ['.O.', 'OjO', '.O.'],
  ch_74: ['.O.', 'OAO', '.O.'],
  ws_01: ['..oooooo..', '.oHHhshho.', 'oHHhwwhBBo', 'oHHhwwhBBo', 'oBBssssBBo', 'oBBBBBBBBo', 'oBSSSSSSBo', '.oSSSSSSo.', '..oooooo..'],
  ws_02: ['..ccc..', '.c...c.', 'c..w..c', 'c.www.c', 'c..w..c', '.c...c.', '..ccc..'],
  ws_03: ['g.....', '.g....', '..g...', '.g....', 'g..ggg'],
  ws_04: ['rrrrrrrrr', '.rgggggr.', '..rgggr..', '...rgr...', '....r....', '...r.r...', '..r.a.r..', '.r.aaa.r.', 'rrrrrrrrr'],
  ws_05: ['......aaa..', '.........a.', '...aa.....a', '.....a....a', '.aa...a....', '...a..a....', '....a......', '....a......'],
  ws_06: ['....www', '..wwccw', 'wwcccw.', '..wcc..', '...w...'],
  ws_07: ['........w', '.......wg', '......wg.', 'w....wg..', 'wg..wg...', '.wgwg....', '..gg.....'],
  ws_08: ['.....a.....', '....aAa....', '...aAAAa...', '...aA!Aa...', '..aAA!AAa..', '..aAA!AAa..', '.aAAA!AAAa.', '.aAAAAAAAa.', 'aAAAA!AAAAa', 'aAAAAAAAAAa', 'aaaaaaaaaaa'],
  ws_09: ['.oooo.', 'oHBBSo', 'oHBBSo', 'oBSSso', '.oooo.'],
  ws_10: ['.oooo.', 'oSBBHo', 'oSBBHo', 'osSSBo', '.oooo.'],
  ws_11: ['.oooooooo.', 'oHccccccHo', 'oHCCCCCCCo', 'oHHAAAAAao', 'oHHMMMMMso', 'oHHMMMMMso', 'oHMMMMMMso', '.oSSSSSSo.', '..oooooo..'],
  ws_12: ['oo', 'oM', 'oS', 'oo'],
  ws_13: ['oooo', 'oHBc', 'oHBc', 'oSsc', 'oooo'],
  ws_14: ['oooo', 'cHBo', 'cSso', 'oooo'],
  ws_15: ['..oo....', '..oHo...', '..oHBo..', '.oHBBSo.', '.oHBBSSo', '..oBSSo.', '...occ..'],
  ws_16: ['......ooo.', '.....oAAo.', '.....oMwo.', '.....oAAo.', '......ooo.', '....oo....', '..oo......', '.cW.......'],
  ws_17: ['..oo....', '.oHBo...', 'oHBBBo..', 'oHBBSSo.', '.oBSSco.', '..occo..'],
  ws_18: ['..ooooo..', '.oRRRRRo.', 'oR..W..Ro', 'oR.W.g.Ro', 'oR..g..Ro', '.oRSSSRo.', '..ooMoo..', '....oMo..', '...oHBo..', '...oHSSo.', '....occ..'],
  ws_19: ['.ooooooo.', 'oRWWsssRo', 'oSppwwwSo', 'oSllllwSo', 'oSmmwwwSo', 'oSppmmmSo', 'oSllwwwSo', 'oSsssssSo', 'oRBBBBBRo', '.ooooooo.'],
  ws_20: ['.ooo', 'cHBo', 'cHBo', 'cSso', '.ooo'],
  ws_21: ['.oooo', 'oHBBc', 'oHBSc', '.oSsc', '..ooo'],
  ws_22: ['.ooooo.', 'oBAAAoo', 'oBAwAoo', 'oBAAAoo', 'oBAAAoo', 'oBAAAoo', 'oBMMMoo', '.ooooo.'],
  ws_23: ['.ooooo.', 'ooAAABo', 'ooAwABo', 'ooAAABo', 'ooAAABo', 'ooAAABo', 'ooMMMBa', '.ooooo.'],
  ws_24: ['.oo..oo.', 'oHBo.oHo', 'oHBo.oHo', 'oHBo.oHo', '.oHBoHBo', '.oHBBBBo', '.oHBBSSo', '..oBSSo.', '..occco.'],
  ws_25: ['.oooo.', 'oHBBBo', 'oHBBSo', '.oSSco', '..occo'],
  ws_26: ['.o.o.o.', 'oHBHBBo', 'oHBBBSo', '.oBSSco', '..occo.'],
  ws_27: ['.o.o.o.', 'oBBHBHo', 'oSBBBHo', 'ocSSBo.', '.occo..'],
  ws_28: ['...g...', '.g.G.g.', '..GwG..', 'gGw.wGg', '..GwG..', '.g.G.g.', '...g...'],
  ws_29: ['.w.', 'wGw', '.w.'],
  ws_30: ['.cccc..', 'cW..cc.', 'c....c.', 'c....c.', '.cccc..', '....cc.', '.....cc', '......c'],
  ws_31: ['..s....s.', '.sS...sS.', '.SW...SW.', '..SS...SS', '..SW..SW.', '.sS..sS..', '.SS..SS..', '..s...s..'],
  ws_32: ['.......www', '.....wwAAw', '...wwAAAAw', '.wwAAwwAA.', 'www..wAA..', '....wwA...', '....w.....'],
  ws_33: ['....aaaa', '....a..a', '....a..a', '....a..a', '..wwa..a', '.waaawwa', '.waa.waa', '..aa..aa'],
  ws_34: ['..jj', '..j.', '..j.', 'wjj.', 'jjj.', '.j..'],
  ws_35: ['..g..', '.gwg.', 'gwWwg', '.gwg.', '..g..'],
  ws_36: ['...y...', '..yWy..', '.yWWWy.', 'yWWWWWg', '.yWWWy.', '..yWy..', '...y...'],
  ws_37: ['.y.', 'yWy', '.y.'],
  ws_38: ['.g.', 'gWg', '.g.'],
  ws_39: ['..oo..', '.oWmo.', 'oWmmdo', 'ommmDo', 'omDDDo', '.oDDo.', '..oo..'],
  ws_40: ['....o....', '...oAo...', '..oAAAo..', '..oAoAo..', '.oAAoAAo.', '.oAAoAAo.', 'oAAAAAAAo', 'oAAAoAAAo', 'ooooooooo'],
  sp_01: ['.aOOOa', 'OSSSSO', 'OWWWWO', '.WWWW.', '.WWWW.', '..aa..'],
  sp_02: ['.aOOa.', 'OSSSSO', 'OWWWWO', 'WWWWWW', '.WWWW.', '..aa..'],
  sp_03: ['.aOOOa', 'OSSSSO', 'OWWWWO', 'WWWWWW', 'WWWWWW', '.WWWW.', '..aa..'],
  sp_04: ['.aOOOOO.', 'OSSSSSOO', 'OWWWWWWO', '.WWWWWW.', '.WWWWW..', '..aaa...'],
  sp_05: ['.aOOOOa.', 'OSSSSSSO', 'OWWWWWWO', 'WWWWWWWO', '.SWWWWS.', '..aaa...'],
  sp_06: ['.aOOOOa.', 'OSSSSSOO', 'OWWWWWWO', 'WWWWWWWW', 'SWWWWWWS', '.SSSSS..', '..aaa...'],
  sp_07: ['RTTR', 'T1PT', 'TMPM', 'MBB2', '.BB.'],
  sp_08: ['RTTR', 'T1PT', 'MPM2', '.BB.'],
  sp_09: ['.RTTR.', 'T11PTT', 'MMPMMM', '.BBB2.'],
  sp_10: ['.RTTR.', 'T11PTT', 'T11PMM', 'M3BB2M', '.BBBB.'],
  sp_11: ['.RTTR.', 'T11PTT', 'T11PMM', 'MMBB2M', '.BBBB.'],
  sp_12: ['.RTTR.', 'T11PTT', 'M11PMM', '.BBB2.'],
  sp_13: ['......ooooooooooooooo......', '....oohhhhhhhhhhhhhhhoo....', '...ohhhbbbbbbbbbbbbbhhho...', '..ohbbSSShhSSSSShhSSSbbho..', '..obbhbbbSSbbbbbSSbbbhhbo..', '.obbbbbbbbbbbbbbbbbbbbbbbo.', '.obbbbbbbbbbbbbbbbbbbbbbbo.', '.odbbbbbbbbbbbbbbbbbbbbddo.'],
  sp_14: ['O.OwwwwwwwO.O', 'OUUwOaaaOwUUO', 'OUUOwOaOwOUUO', '.OUwOaaaOwUO.', '..OUOaaaOUO..', '...OOaaaOO...', '....OaaaO....', '....OaaaO....', '.....OaO.....']
}
