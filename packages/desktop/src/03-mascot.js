// ── True 64x64 HD Pixel-Art Living Mascot System (crispEdges, 8x Studio) ───
/**
 * hermes-swarm — True 64x64 HD Pixel-Art Character System (pixel_mascot.mjs)
 *
 * Pure integer pixel art (viewBox="0 0 64 64", shapeRendering="crispEdges", exact 8x -> 512x512).
 * Zero Bezier curves, zero #hex literals (100% rgb()/rgba()), zero forbidden words,
 * zero plugin_validate_desktop hazards, browser/Electron/SSR ESM safe.
 *
 * Implements the full Palette Bible (6 hue-shifted skin tones, 4 face/eye archetypes with
 * freckles & beauty marks, 14 hue-shifted hair ramps with selective outlines, 10 pixel hairstyles,
 * 10 pixel wardrobes, 26 unique role personas + 8 non-repetitive individual coder personas).
 */

export const PX_SIZE = 64
export const MASCOT_VIEWBOX = '0 0 64 64'

export const MASCOT_STATES = [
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
  'blocked'
]

export const IDLE_VARIANTS = ['coffee', 'phone', 'music']

// ── Pure rgb()/rgba() color math (zero #hex literals anywhere) ──────────────

const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v)
const rgb = (c, a) =>
  a != null
    ? `rgba(${clamp(Math.round(c[0]), 0, 255)},${clamp(Math.round(c[1]), 0, 255)},${clamp(Math.round(c[2]), 0, 255)},${a})`
    : `rgb(${clamp(Math.round(c[0]), 0, 255)},${clamp(Math.round(c[1]), 0, 255)},${clamp(Math.round(c[2]), 0, 255)})`
const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
const hi = (c, t, a) => rgb(mix(c, [255, 252, 240], t), a)
const lo = (c, t, a) => rgb(mix(c, [28, 17, 44], t), a)

// ── Core Ink, Selective Outlines & Workstation Palette (from palette_bible.json) ──

export const CORE_INK = {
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

export const WORKSTATION_SURFACE = {
  deskTop: 'rgb(22,25,40)',
  deskRim: 'rgb(42,48,74)',
  deskEdge: 'rgb(13,15,26)',
  deskMat: 'rgb(30,35,56)',
  bezelDark: 'rgb(30,36,56)',
  bezelMid: 'rgb(54,63,94)',
  bezelRim: 'rgb(122,138,178)',
  keyChassis: 'rgb(34,40,62)',
  keyCap: 'rgb(78,90,126)',
  keyCapHi: 'rgb(118,132,174)',
  keyCapShade: 'rgb(48,56,84)',
  mouseBody: 'rgb(60,70,102)',
  mouseHi: 'rgb(106,120,164)',
  shirtWhite: 'rgb(246,248,255)',
  shirtShade: 'rgb(210,218,240)',
  goldBright: 'rgb(255,218,104)',
  goldMid: 'rgb(242,182,66)',
  goldShade: 'rgb(192,132,42)',
  emerald: 'rgb(64,226,156)',
  emeraldDark: 'rgb(34,154,108)',
  amber: 'rgb(250,176,56)',
  coral: 'rgb(246,88,108)',
  cyanSoft: 'rgb(114,230,255)',
  ceramicMug: 'rgb(246,246,252)',
  ceramicShade: 'rgb(198,204,228)',
  coffeeRich: 'rgb(104,60,44)',
  steamWisp: 'rgba(232,244,255,0.78)',
  phoneShell: 'rgb(44,48,74)',
  phoneScreen: 'rgb(216,238,255)',
  phoneGlowFace: 'rgba(182,226,255,0.34)',
  cardDarkHalo: 'rgb(16,18,28)',
  cardLightHalo: 'rgb(30,32,48)'
}

// ── 6 Natural Hue-Shifted Skin Tone Ramps (100% Opaque Pre-Blended Blush & Freckles!) ──

export const SKIN_TONES = {
  porcelain: {
    label: 'Porcelain Ivory',
    highlight: 'rgb(255,248,243)',
    base: 'rgb(255,236,226)',
    softShade: 'rgb(240,200,192)',
    deepContour: 'rgb(214,156,158)',
    blush: 'rgb(253,196,202)',
    blushWarm: 'rgb(251,164,180)',
    selOut: 'rgb(68,38,62)',
    freckle: 'rgb(220,174,172)'
  },
  warm_peach: {
    label: 'Warm Studio Peach',
    highlight: 'rgb(255,244,232)',
    base: 'rgb(252,224,204)',
    softShade: 'rgb(236,184,162)',
    deepContour: 'rgb(206,136,124)',
    blush: 'rgb(250,184,178)',
    blushWarm: 'rgb(246,152,158)',
    selOut: 'rgb(76,38,52)',
    freckle: 'rgb(214,156,142)'
  },
  golden_honey: {
    label: 'Golden Sunlit Honey',
    highlight: 'rgb(252,232,202)',
    base: 'rgb(242,202,158)',
    softShade: 'rgb(220,162,118)',
    deepContour: 'rgb(184,116,84)',
    blush: 'rgb(243,170,142)',
    blushWarm: 'rgb(239,140,124)',
    selOut: 'rgb(78,38,44)',
    freckle: 'rgb(192,134,104)'
  },
  olive_tan: {
    label: 'Warm Olive Tan',
    highlight: 'rgb(242,218,188)',
    base: 'rgb(222,186,144)',
    softShade: 'rgb(192,146,110)',
    deepContour: 'rgb(154,102,78)',
    blush: 'rgb(223,154,132)',
    blushWarm: 'rgb(219,128,118)',
    selOut: 'rgb(72,38,44)',
    freckle: 'rgb(168,122,94)'
  },
  caramel_bronze: {
    label: 'Warm Caramel Bronze',
    highlight: 'rgb(224,180,144)',
    base: 'rgb(196,142,102)',
    softShade: 'rgb(162,102,74)',
    deepContour: 'rgb(122,66,54)',
    blush: 'rgb(204,122,108)',
    blushWarm: 'rgb(202,102,102)',
    selOut: 'rgb(62,28,38)',
    freckle: 'rgb(138,84,66)'
  },
  deep_espresso: {
    label: 'Luminous Deep Espresso',
    highlight: 'rgb(168,118,90)',
    base: 'rgb(128,80,58)',
    softShade: 'rgb(96,52,44)',
    deepContour: 'rgb(64,32,36)',
    blush: 'rgb(154,78,80)',
    blushWarm: 'rgb(172,72,86)',
    selOut: 'rgb(40,18,28)',
    freckle: 'rgb(96,54,48)'
  }
}

export const FACE_STYLES = ['bright_anime', 'cool_sharp', 'cozy_gentle', 'lively_wink']

// ── 14 Curated Hue-Shifted Pixel Hair Ramps ─────────────────────────────────

export const HAIR_RAMPS = {
  midnight_indigo: { shineBand: 'rgb(142,162,244)', highlight: 'rgb(92,102,178)', base: 'rgb(56,58,116)', shadow: 'rgb(38,34,78)', deepShadow: 'rgb(26,20,54)', selOut: 'rgb(18,12,38)' },
  royal_gold: { shineBand: 'rgb(255,246,188)', highlight: 'rgb(255,222,126)', base: 'rgb(242,188,82)', shadow: 'rgb(202,134,54)', deepShadow: 'rgb(146,84,44)', selOut: 'rgb(92,46,34)' },
  orchid_violet: { shineBand: 'rgb(242,228,255)', highlight: 'rgb(218,194,252)', base: 'rgb(178,136,238)', shadow: 'rgb(126,84,196)', deepShadow: 'rgb(82,48,144)', selOut: 'rgb(48,26,92)' },
  electric_cyan: { shineBand: 'rgb(214,252,255)', highlight: 'rgb(142,234,255)', base: 'rgb(74,196,238)', shadow: 'rgb(44,136,194)', deepShadow: 'rgb(28,88,146)', selOut: 'rgb(18,52,98)' },
  sakura_rose: { shineBand: 'rgb(255,228,242)', highlight: 'rgb(254,182,216)', base: 'rgb(242,134,186)', shadow: 'rgb(198,84,148)', deepShadow: 'rgb(142,48,106)', selOut: 'rgb(86,26,68)' },
  mint_emerald: { shineBand: 'rgb(220,255,240)', highlight: 'rgb(144,242,198)', base: 'rgb(82,214,162)', shadow: 'rgb(44,154,118)', deepShadow: 'rgb(28,104,88)', selOut: 'rgb(18,62,56)' },
  cobalt_blue: { shineBand: 'rgb(208,234,255)', highlight: 'rgb(146,192,250)', base: 'rgb(96,144,234)', shadow: 'rgb(58,92,184)', deepShadow: 'rgb(38,58,132)', selOut: 'rgb(24,36,86)' },
  copper_ginger: { shineBand: 'rgb(255,234,198)', highlight: 'rgb(254,194,136)', base: 'rgb(236,138,82)', shadow: 'rgb(184,86,56)', deepShadow: 'rgb(132,52,44)', selOut: 'rgb(78,28,32)' },
  crimson_berry: { shineBand: 'rgb(255,214,224)', highlight: 'rgb(250,136,158)', base: 'rgb(224,78,108)', shadow: 'rgb(168,44,82)', deepShadow: 'rgb(112,26,62)', selOut: 'rgb(68,16,42)' },
  warm_chestnut: { shineBand: 'rgb(236,198,170)', highlight: 'rgb(194,136,104)', base: 'rgb(144,88,66)', shadow: 'rgb(104,54,48)', deepShadow: 'rgb(72,32,38)', selOut: 'rgb(44,18,28)' },
  silver_frost: { shineBand: 'rgb(252,254,255)', highlight: 'rgb(226,232,248)', base: 'rgb(182,192,222)', shadow: 'rgb(124,132,174)', deepShadow: 'rgb(82,86,132)', selOut: 'rgb(48,48,84)' },
  sunlit_amber: { shineBand: 'rgb(255,250,206)', highlight: 'rgb(254,228,128)', base: 'rgb(244,192,72)', shadow: 'rgb(196,132,44)', deepShadow: 'rgb(142,84,36)', selOut: 'rgb(88,46,26)' },
  teal_lagoon: { shineBand: 'rgb(214,254,250)', highlight: 'rgb(138,240,230)', base: 'rgb(74,202,196)', shadow: 'rgb(42,142,146)', deepShadow: 'rgb(26,92,106)', selOut: 'rgb(16,54,68)' },
  plum_ebony: { shineBand: 'rgb(154,126,184)', highlight: 'rgb(104,76,136)', base: 'rgb(66,44,94)', shadow: 'rgb(44,28,68)', deepShadow: 'rgb(30,18,50)', selOut: 'rgb(20,10,36)' }
}

// ── All 26 Role Personas + 8 Non-Repetitive Individual Coder Personas ───────

const ROLE_PERSONAS = {
  coordinator: { hairstyle: 'hime_cut', hairRamp: 'midnight_indigo', wardrobe: 'coord_blazer', outfitRgb: [182, 114, 42], accentRgb: [255, 194, 66], jewelRgb: [244, 78, 118], accessory: 'crown', skinTone: 'porcelain', faceStyle: 'bright_anime', alias: 'orchestrator' },
  primary: { hairstyle: 'half_up_ribbon', hairRamp: 'orchid_violet', wardrobe: 'coord_blazer', outfitRgb: [116, 78, 196], accentRgb: [186, 128, 255], jewelRgb: [116, 236, 255], accessory: 'star_halo', skinTone: 'warm_peach', faceStyle: 'bright_anime', alias: 'owner|authority' },
  lead: { hairstyle: 'high_ponytail', hairRamp: 'cobalt_blue', wardrobe: 'rolled_vest_shirt', outfitRgb: [52, 118, 196], accentRgb: [88, 194, 255], jewelRgb: [255, 220, 98], accessory: 'captain_star', skinTone: 'golden_honey', faceStyle: 'lively_wink', alias: 'supervisor|sub coordinator' },
  architect: { hairstyle: 'shoulder_waves', hairRamp: 'cobalt_blue', wardrobe: 'rolled_vest_shirt', outfitRgb: [58, 86, 178], accentRgb: [104, 164, 255], jewelRgb: [255, 212, 108], accessory: 'thin_glasses', skinTone: 'olive_tan', faceStyle: 'cool_sharp', alias: '(?<!release )manager' },
  strategist: { hairstyle: 'side_braid', hairRamp: 'orchid_violet', wardrobe: 'tactical_trench', outfitRgb: [92, 62, 168], accentRgb: [164, 120, 252], jewelRgb: [252, 206, 94], accessory: 'chess_pin', skinTone: 'caramel_bronze', faceStyle: 'cool_sharp', alias: 'strategy' },
  planner: { hairstyle: 'wavy_bob', hairRamp: 'copper_ginger', wardrobe: 'cozy_cardigan', outfitRgb: [212, 108, 68], accentRgb: [255, 152, 92], jewelRgb: [255, 238, 142], accessory: 'dual_clips', skinTone: 'warm_peach', faceStyle: 'cozy_gentle', alias: 'plan|roadmap|pm' },
  coder: { hairstyle: 'twin_tails', hairRamp: 'electric_cyan', wardrobe: 'cyber_hoodie', outfitRgb: [38, 134, 192], accentRgb: [52, 214, 255], jewelRgb: [164, 255, 250], accessory: 'code_clip', skinTone: 'porcelain', faceStyle: 'lively_wink', alias: '' },
  designer: { hairstyle: 'studio_bun', hairRamp: 'sakura_rose', wardrobe: 'knit_beret_sweater', outfitRgb: [206, 74, 142], accentRgb: [255, 118, 196], jewelRgb: [255, 226, 132], accessory: 'beret_stylus', skinTone: 'golden_honey', faceStyle: 'bright_anime', alias: 'design\\w*|ui|ux(?! critic)|pixel|artist' },
  documenter: { hairstyle: 'side_braid', hairRamp: 'silver_frost', wardrobe: 'cozy_cardigan', outfitRgb: [122, 92, 182], accentRgb: [182, 146, 252], jewelRgb: [248, 234, 196], accessory: 'quill_pin', skinTone: 'deep_espresso', faceStyle: 'cozy_gentle', alias: 'docs?|readme|writer' },
  verifier: { hairstyle: 'wavy_bob', hairRamp: 'mint_emerald', wardrobe: 'rolled_vest_shirt', outfitRgb: [42, 150, 112], accentRgb: [68, 228, 156], jewelRgb: [244, 255, 206], accessory: 'check_glasses', skinTone: 'warm_peach', faceStyle: 'cool_sharp', alias: 'verify|tester|qa|review|fact checker' },
  auditor: { hairstyle: 'wavy_bob', hairRamp: 'silver_frost', wardrobe: 'tactical_trench', outfitRgb: [74, 84, 148], accentRgb: [134, 150, 252], jewelRgb: [252, 196, 94], accessory: 'rect_glasses', skinTone: 'olive_tan', faceStyle: 'cool_sharp', alias: 'audit|forensics|inspector|skeptic|a11y' },
  breaker: { hairstyle: 'wolf_cut', hairRamp: 'crimson_berry', wardrobe: 'street_bomber', outfitRgb: [184, 42, 68], accentRgb: [255, 76, 98], jewelRgb: [255, 196, 86], accessory: 'cyber_horns', skinTone: 'caramel_bronze', faceStyle: 'lively_wink', alias: 'fuzzer|red team|adversarial' },
  debugger: { hairstyle: 'pixie_ahoge', hairRamp: 'mint_emerald', wardrobe: 'ops_tech_vest', outfitRgb: [92, 152, 44], accentRgb: [148, 236, 74], jewelRgb: [255, 204, 82], accessory: 'loupe_clip', skinTone: 'porcelain', faceStyle: 'cool_sharp', alias: 'debug\\w*|triage|bisect|bug' },
  security: { hairstyle: 'wolf_cut', hairRamp: 'plum_ebony', wardrobe: 'tactical_trench', outfitRgb: [48, 96, 122], accentRgb: [82, 196, 220], jewelRgb: [238, 78, 104], accessory: 'visor_shield', skinTone: 'deep_espresso', faceStyle: 'cool_sharp', alias: 'sec|infosec|appsec|secops|guard' },
  perf: { hairstyle: 'pixie_ahoge', hairRamp: 'sunlit_amber', wardrobe: 'street_bomber', outfitRgb: [196, 142, 28], accentRgb: [255, 220, 62], jewelRgb: [116, 246, 255], accessory: 'bolt_pins', skinTone: 'golden_honey', faceStyle: 'lively_wink', alias: 'performance|bench\\w*|profil\\w*|optim\\w*' },
  devops: { hairstyle: 'studio_bun', hairRamp: 'teal_lagoon', wardrobe: 'ops_tech_vest', outfitRgb: [42, 114, 134], accentRgb: [68, 192, 212], jewelRgb: [248, 146, 62], accessory: 'aviator_goggles', skinTone: 'olive_tan', faceStyle: 'bright_anime', alias: 'sre|infra|ci|cd|deploy\\w*|release' },
  researcher: { hairstyle: 'half_up_ribbon', hairRamp: 'teal_lagoon', wardrobe: 'lab_turtleneck', outfitRgb: [44, 144, 138], accentRgb: [76, 230, 220], jewelRgb: [255, 226, 128], accessory: 'scholar_glasses', skinTone: 'porcelain', faceStyle: 'cozy_gentle', alias: 'research|investigator|scout|explorer' },
  librarian: { hairstyle: 'studio_bun', hairRamp: 'warm_chestnut', wardrobe: 'cozy_cardigan', outfitRgb: [142, 78, 134], accentRgb: [218, 134, 202], jewelRgb: [244, 214, 132], accessory: 'round_glasses', skinTone: 'caramel_bronze', faceStyle: 'cozy_gentle', alias: 'curator|archivist' },
  briefer: { hairstyle: 'wavy_bob', hairRamp: 'electric_cyan', wardrobe: 'coord_blazer', outfitRgb: [58, 126, 188], accentRgb: [104, 204, 255], jewelRgb: [255, 220, 124], accessory: 'comms_ear', skinTone: 'warm_peach', faceStyle: 'bright_anime', alias: 'brief' },
  analyst: { hairstyle: 'shoulder_waves', hairRamp: 'midnight_indigo', wardrobe: 'lab_turtleneck', outfitRgb: [46, 122, 176], accentRgb: [86, 204, 255], jewelRgb: [255, 218, 96], accessory: 'hud_glasses', skinTone: 'deep_espresso', faceStyle: 'cool_sharp', alias: 'analytics|data|metrics' },
  secretary: { hairstyle: 'half_up_ribbon', hairRamp: 'sakura_rose', wardrobe: 'cozy_cardigan', outfitRgb: [192, 82, 138], accentRgb: [248, 138, 196], jewelRgb: [255, 236, 188], accessory: 'satin_bow', skinTone: 'porcelain', faceStyle: 'cozy_gentle', alias: 'scribe|minutes' },
  chore: { hairstyle: 'pixie_ahoge', hairRamp: 'warm_chestnut', wardrobe: 'studio_tee_phones', outfitRgb: [62, 152, 102], accentRgb: [106, 228, 148], jewelRgb: [255, 242, 138], accessory: 'leaf_pin', skinTone: 'golden_honey', faceStyle: 'cozy_gentle', alias: 'janitor|hygiene|cleanup|steward' },
  editor: { hairstyle: 'shoulder_waves', hairRamp: 'crimson_berry', wardrobe: 'knit_beret_sweater', outfitRgb: [156, 56, 98], accentRgb: [232, 106, 152], jewelRgb: [255, 206, 94], accessory: 'pen_accent', skinTone: 'olive_tan', faceStyle: 'cool_sharp', alias: 'edit\\w*|copywriter|copy|proofread\\w*' },
  critic: { hairstyle: 'hime_cut', hairRamp: 'plum_ebony', wardrobe: 'tactical_trench', outfitRgb: [178, 52, 74], accentRgb: [248, 104, 124], jewelRgb: [236, 244, 255], accessory: 'cat_glasses', skinTone: 'warm_peach', faceStyle: 'cool_sharp', alias: 'critique|ux critic' },
  synthesizer: { hairstyle: 'twin_tails', hairRamp: 'orchid_violet', wardrobe: 'studio_tee_phones', outfitRgb: [138, 74, 194], accentRgb: [196, 118, 255], jewelRgb: [108, 238, 242], accessory: 'prism_rings', skinTone: 'deep_espresso', faceStyle: 'bright_anime', alias: 'synth\\w*|distill\\w*|summar\\w*' },
  refinery: { hairstyle: 'high_ponytail', hairRamp: 'copper_ginger', wardrobe: 'ops_tech_vest', outfitRgb: [192, 98, 44], accentRgb: [255, 148, 62], jewelRgb: [116, 238, 255], accessory: 'foundry_goggles', skinTone: 'caramel_bronze', faceStyle: 'lively_wink', alias: 'merge|integrat\\w*' }
}

export const CODER_PERSONAS = [
  { id: 'coder_0_cyan_twin', hairstyle: 'twin_tails', hairRamp: 'electric_cyan', wardrobe: 'cyber_hoodie', outfitRgb: [38, 134, 192], accentRgb: [52, 214, 255], jewelRgb: [164, 255, 250], accessory: 'code_clip', skinTone: 'porcelain', faceStyle: 'lively_wink' },
  { id: 'coder_1_chestnut_ponytail', hairstyle: 'high_ponytail', hairRamp: 'warm_chestnut', wardrobe: 'street_bomber', outfitRgb: [68, 118, 176], accentRgb: [96, 204, 255], jewelRgb: [255, 210, 96], accessory: 'dual_clips', skinTone: 'caramel_bronze', faceStyle: 'bright_anime' },
  { id: 'coder_2_indigo_wolf', hairstyle: 'wolf_cut', hairRamp: 'midnight_indigo', wardrobe: 'ops_tech_vest', outfitRgb: [52, 92, 158], accentRgb: [78, 224, 218], jewelRgb: [255, 176, 92], accessory: 'thin_glasses', skinTone: 'olive_tan', faceStyle: 'cool_sharp' },
  { id: 'coder_3_ginger_pixie', hairstyle: 'pixie_ahoge', hairRamp: 'copper_ginger', wardrobe: 'studio_tee_phones', outfitRgb: [48, 144, 132], accentRgb: [116, 240, 186], jewelRgb: [255, 222, 108], accessory: 'comms_ear', skinTone: 'warm_peach', faceStyle: 'cozy_gentle' },
  { id: 'coder_4_ebony_bun', hairstyle: 'studio_bun', hairRamp: 'plum_ebony', wardrobe: 'rolled_vest_shirt', outfitRgb: [72, 94, 174], accentRgb: [132, 188, 255], jewelRgb: [255, 204, 116], accessory: 'hud_glasses', skinTone: 'deep_espresso', faceStyle: 'cool_sharp' },
  { id: 'coder_5_silver_bob', hairstyle: 'wavy_bob', hairRamp: 'silver_frost', wardrobe: 'cozy_cardigan', outfitRgb: [56, 128, 162], accentRgb: [108, 226, 255], jewelRgb: [248, 144, 196], accessory: 'round_glasses', skinTone: 'golden_honey', faceStyle: 'cozy_gentle' },
  { id: 'coder_6_teal_waves', hairstyle: 'shoulder_waves', hairRamp: 'teal_lagoon', wardrobe: 'tactical_trench', outfitRgb: [42, 108, 148], accentRgb: [84, 234, 214], jewelRgb: [255, 214, 96], accessory: 'visor_shield', skinTone: 'warm_peach', faceStyle: 'bright_anime' },
  { id: 'coder_7_violet_braid', hairstyle: 'side_braid', hairRamp: 'orchid_violet', wardrobe: 'knit_beret_sweater', outfitRgb: [86, 74, 172], accentRgb: [174, 142, 255], jewelRgb: [114, 236, 255], accessory: 'bolt_pins', skinTone: 'deep_espresso', faceStyle: 'lively_wink' }
]

// Curated zero-collision slots for common coder teammate handles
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

export const MASCOT_ROLES = Object.keys(ROLE_PERSONAS)

const ROLE_MATCHERS = MASCOT_ROLES.filter(r => ROLE_PERSONAS[r].alias).map(r => [
  r,
  new RegExp(`\\b(${r === 'coordinator' ? '(?<!sub )coordinator' : r}|${ROLE_PERSONAS[r].alias})\\b`)
])

const hashSeed = str => {
  const s = String(str || 'hermes')
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return h >>> 0
}

export function normalizeAvatarRole(explicit, roleProfile, name) {
  const r = String(explicit || '')
    .toLowerCase()
    .trim()
    .replace(/[_-]+/g, ' ')
  if (ROLE_PERSONAS[r]) return r
  const combined = `${roleProfile || ''} ${name || ''}`.toLowerCase().replace(/[_-]+/g, ' ')
  for (const [k, re] of ROLE_MATCHERS) {
    if (re.test(combined)) return k
  }
  return 'coder'
}

export function getMemberPersona(role = 'coder', memberName = '', sessionId = '') {
  const norm = normalizeAvatarRole(role)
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

  const skin = SKIN_TONES[spec.skinTone] || SKIN_TONES.porcelain
  const hair = HAIR_RAMPS[spec.hairRamp] || HAIR_RAMPS.electric_cyan
  const wardrobe = spec.wardrobe
  const outfit = rgb(spec.outfitRgb)
  const outfitHi = hi(spec.outfitRgb, 0.30)
  const outfitLo = lo(spec.outfitRgb, 0.34)
  const outfitDeep = lo(spec.outfitRgb, 0.54)
  const sleeve =
    wardrobe === 'lab_turtleneck' || wardrobe === 'rolled_vest_shirt'
      ? WORKSTATION_SURFACE.shirtWhite
      : wardrobe === 'ops_tech_vest'
      ? rgb(spec.accentRgb)
      : wardrobe === 'street_bomber'
      ? outfitDeep
      : outfit
  const cuff =
    wardrobe === 'lab_turtleneck' || wardrobe === 'rolled_vest_shirt'
      ? WORKSTATION_SURFACE.shirtShade
      : wardrobe === 'ops_tech_vest'
      ? hi(spec.accentRgb, 0.35)
      : outfitHi

  return {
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
    wardrobeRamp: { base: outfit, hi: outfitHi, lo: outfitLo, deep: outfitDeep, sleeve, cuff },
    outfitRgb: spec.outfitRgb,
    accentRgb: spec.accentRgb,
    jewelRgb: spec.jewelRgb
  }
}

export function getPersonaMeta(role = 'coder', memberName = '', sessionId = '') {
  const p = getMemberPersona(role, memberName, sessionId)
  return {
    role: p.role,
    variantId: p.variantId,
    hairstyle: p.hairstyle,
    hairRamp: p.hairRamp,
    wardrobe: p.wardrobe,
    accessory: p.accessory,
    skinTone: p.skinTone,
    faceStyle: p.faceStyle
  }
}

const _palCache = new Map()

export function getAvatarPalette(role = 'coder', memberNameOrPersona = '', sessionId = '') {
  const persona =
    memberNameOrPersona && typeof memberNameOrPersona === 'object' && memberNameOrPersona.skin && memberNameOrPersona.hair
      ? memberNameOrPersona
      : getMemberPersona(role, typeof memberNameOrPersona === 'string' ? memberNameOrPersona : '', sessionId)
  const key = persona.variantId || persona.role || 'coder'
  if (_palCache.has(key)) return _palCache.get(key)
  const { outfitRgb, accentRgb, jewelRgb, skin, hair, wardrobeRamp } = persona
  const pal = {
    bg: rgb(accentRgb, 0.15),
    bd: rgb(accentRgb, 0.42),
    aura: rgb(accentRgb, 0.30),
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
    eyeTop: lo(accentRgb, 0.50),
    eyeMid: rgb(accentRgb),
    eyeBot: hi(accentRgb, 0.64),
    eyeRim: lo(accentRgb, 0.68),
    jewel: rgb(jewelRgb),
    jewelHi: hi(jewelRgb, 0.56),
    jewelLo: lo(jewelRgb, 0.36),
    scrBg: rgb(mix([13, 17, 32], accentRgb, 0.16)),
    scrBg2: rgb(mix([20, 26, 48], accentRgb, 0.28)),
    tileTop: rgb(mix([20, 22, 36], accentRgb, 0.15)),
    tileBot: rgb(mix([11, 13, 24], outfitRgb, 0.16)),
    surface: WORKSTATION_SURFACE,
    ink: CORE_INK
  }
  _palCache.set(key, pal)
  return pal
}

export function resolveIdleVariant(seed = '', role = 'coder', explicit = '') {
  const ex = String(explicit || '').toLowerCase().trim()
  if (IDLE_VARIANTS.includes(ex)) return ex
  return IDLE_VARIANTS[hashSeed(`${role}:${seed}`) % IDLE_VARIANTS.length]
}

export function resolveAvatarAnimState({ state = '', phase = '', activityKind = '', retired = false } = {}) {
  if (retired) return 'done'
  const st = String(state || '').toLowerCase().trim()
  const ph = String(phase || '').toLowerCase().trim()
  const ak = String(activityKind || '').toLowerCase().trim()
  if (['done', 'dormant', 'completed', 'retired', 'departed', 'closed', 'shipped'].includes(st) || ak === 'done') return 'done'
  if (['blocked', 'failed', 'error', 'waiting_escalation', 'attention'].includes(st) || ak === 'blocked') return 'blocked'
  if (MASCOT_STATES.includes(ak)) return ak
  if (ak === 'think' || ph === 'thinking' || ph === 'reasoning') return 'thinking'
  if (ak === 'edit' || ak === 'write' || ph === 'streaming') return 'writing'
  if (ak === 'read') return 'reading'
  if (ak === 'search') return 'searching'
  if (ak === 'run' || ak === 'tool' || ph === 'tool_running') return 'running'
  if (ak === 'coord' || ak === 'coordinate') return 'coordinating'
  if (ak === 'review' || st === 'review') return 'reviewing'
  if (ak === 'wait' || ph === 'awaiting_tool') return 'waiting_tool'
  if (['active', 'working'].includes(st)) return 'writing'
  if (['idle', 'waiting', 'parked', 'standby', 'queued', 'pending'].includes(st)) return 'standby'
  return 'standby'
}

// ── Integer Pixel Grid & Horizontal-Run SVG <path> Compiler ─────────────────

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
  if (!col) return
  for (let y = y0; y < y0 + h; y++) {
    for (let x = x0; x < x0 + w; x++) setPx(g, x, y, col)
  }
}

export function drawSprite(g, x0, y0, rows, charMap) {
  for (let ry = 0; ry < rows.length; ry++) {
    const row = rows[ry]
    for (let rx = 0; rx < row.length; rx++) {
      const ch = row[rx]
      if (ch === '.' || ch === ' ') continue
      const col = charMap[ch]
      if (col) setPx(g, x0 + rx, y0 + ry, col)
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

// ── State -> Expression / Gaze / Mouth / Blush Table ────────────────────────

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
  blocked: { eyes: 'wide', gaze: [0, 0], brow: 'alert', mouth: 'surprised', blush: 'soft' }
}

// ── 1. Pixel Head, Face, Neck, Ear & Cheek Archetypes (x: 27..49, y: 16..39) ─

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
  drawSprite(
    g,
    35,
    35,
    [
      'oddddo',
      'osddso',
      'osppso',
      'opppso',
      'opppso',
      '.pppp.'
    ],
    neckMap
  )

  // Right ear (smooth 3/4 portrait ear x: 46..49, y: 24..28, ZERO spaces!)
  drawSprite(
    g,
    46,
    24,
    [
      'soo.',
      'pdpo',
      'pspo',
      'pdpo',
      'soo.'
    ],
    neckMap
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
    ? [
        '.aOOOa',
        'OSSSSO',
        'OWWWWO',
        '.WWWW.',
        '.WWWW.',
        '..aa..'
      ]
    : isGentle
    ? [
        '.aOOa.',
        'OSSSSO',
        'OWWWWO',
        'WWWWWW',
        '.WWWW.',
        '..aa..'
      ]
    : [
        '.aOOOa',
        'OSSSSO',
        'OWWWWO',
        'WWWWWW',
        'WWWWWW',
        '.WWWW.',
        '..aa..'
      ]
  // Right Eye (viewer side, lush 7x7 or 7x6 x: 38..45, y: 22..28)
  const rightFrame = isSharp
    ? [
        '.aOOOOO.',
        'OSSSSSOO',
        'OWWWWWWO',
        '.WWWWWW.',
        '.WWWWW..',
        '..aaa...'
      ]
    : isGentle
    ? [
        '.aOOOOa.',
        'OSSSSSSO',
        'OWWWWWWO',
        'WWWWWWWO',
        '.SWWWWS.',
        '..aaa...'
      ]
    : [
        '.aOOOOa.',
        'OSSSSSOO',
        'OWWWWWWO',
        'WWWWWWWW',
        'SWWWWWWS',
        '.SSSSS..',
        '..aaa...'
      ]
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
    ? [
        'R T T R',
        'T 1 P T',
        'T M P M',
        'M B B 2',
        '. B B .'
      ]
    : [
        'R T T R',
        'T 1 P T',
        'M P M 2',
        '. B B .'
      ]
  // Lush 6px viewer-side jewel iris (clean interior, 2x2 glossy catchlight + lower pastel crescent!)
  const rightIris = isSharp
    ? [
        '. R T T R .',
        'T 1 1 P T T',
        'M M P M M M',
        '. B B B 2 .'
      ]
    : isWink
    ? [
        '. R T T R .',
        'T 1 1 P T T',
        'T 1 1 P M M',
        'M 3 B B 2 M',
        '. B B B B .'
      ]
    : isTall
    ? [
        '. R T T R .',
        'T 1 1 P T T',
        'T 1 1 P M M',
        'M M B B 2 M',
        '. B B B B .'
      ]
    : [
        '. R T T R .',
        'T 1 1 P T T',
        'M 1 1 P M M',
        '. B B B 2 .'
      ]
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
  drawSprite(g, 29, 26, ['O....O', '.OOOO.'], bm)
  drawSprite(g, 38, 26, ['O.....OO', '.OOOOO..'], bm)
}

function paintEyesHappy(g, persona, pal, isDone) {
  const sk = persona.skin
  const hm = { O: CORE_INK.masterInk, g: WORKSTATION_SURFACE.goldBright, j: pal.jewelHi }
  fillRect(g, 29, 22, 6, 7, sk.base)
  fillRect(g, 38, 22, 8, 7, sk.base)
  // Joyful ^_^ curved smiling crescent pixel eyes!
  drawSprite(g, 29, 24, ['..OO..', '.O..O.', 'O....O'], hm)
  drawSprite(g, 38, 24, ['..OOO..', '.O...O.', 'O.....O'], hm)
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
  drawSprite(g, 29, 24, ['OOOOOO', 'W1PBTW', '.WBBW.'], sm)
  drawSprite(g, 38, 24, ['OOOOOOO.', 'WW1PBMWO', '.WWBBW..'], sm)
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
  drawSprite(
    g,
    29,
    21,
    [
      '..OO..',
      '.OWWO.',
      'OW1PWO',
      'OWMPWO',
      'OWBBWO',
      '.OWWO.',
      '..aa..'
    ],
    wm
  )
  drawSprite(
    g,
    38,
    21,
    [
      '..OOO..',
      '.OWWWO.',
      'OWW1PWO',
      'OWWMPWO',
      'OWWBBWO',
      '.OWWWO.',
      '..aaa..'
    ],
    wm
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
      drawSprite(g, 35, 31, ['LWWL', 'LTTL', '.LL.'], m)
      break
    case 'cheerful':
      drawSprite(g, 34, 31, ['L...L', '.LLL.'], m)
      break
    case 'curious':
      drawSprite(g, 35, 31, ['.LL.', 'L..L'], m)
      break
    case 'sipping':
      drawSprite(g, 36, 31, ['LL', 'TT'], m)
      break
    case 'surprised':
      drawSprite(g, 35, 31, ['.L.', 'LIL', '.L.'], m)
      break
    case 'reviewing':
      drawSprite(g, 35, 31, ['...L', 'LLL.'], m)
      break
    case 'focused':
    default:
      drawSprite(g, 35, 31, ['LLL'], m)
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
    drawSprite(
      g,
      47,
      11,
      [
        '..OO..',
        '.OAAO.',
        'OAaaAO',
        'OajaaO',
        '.OaaO.',
        '..OaaO',
        '...OaO'
      ],
      hm
    )
  } else if (st === 'high_ponytail') {
    // Dramatic high sweeping pixel ponytail arcing down right (x: 49..61, y: 12..47)!
    drawSprite(
      g,
      47,
      11,
      [
        '...oooo....',
        '..ohhhho...',
        '.OahSSbbo..',
        'OajabShbbo.',
        '.Oaaobhbbo.',
        '..OO.obbbho',
        '.....obbbho',
        '.....obbbho',
        '.....odbbho',
        '.....odbbho',
        '.....odbbbo',
        '.....oddbbo',
        '....ooddbbo',
        '....odddbbo',
        '....odddbo.',
        '....oDddbo.',
        '...ooDdbo..',
        '...oDDbo...',
        '...oDdo....',
        '..ooDo.....',
        '..ooo......'
      ],
      hm
    )
  } else if (st === 'twin_tails') {
    // Left twin-tail (x: 21..27, y: 17..48) + Right bouncy twin-tail (x: 49..60, y: 16..48) + glowing ties!
    drawSprite(
      g,
      21,
      16,
      [
        '...OO..',
        '..OaaO.',
        '.obhbo.',
        'obShbo.',
        'obbddo.',
        'obbddo.',
        'obbddo.',
        'obbddo.',
        'obbddo.',
        'odbddo.',
        'odbddo.',
        'oDbddo.',
        'oDbddo.',
        '.oDddo.',
        '.oDdo..',
        '..ooo..'
      ],
      hm
    )
    drawSprite(
      g,
      49,
      15,
      [
        '.OO.......',
        'OajO......',
        'OaaOo.....',
        '.OOobbo...',
        '...obhbo..',
        '...obShbo.',
        '...obbhhbo',
        '...obbShbo',
        '...obbbhbo',
        '...obbbhbo',
        '...odbbbbo',
        '...odbbbbo',
        '...odddbbo',
        '...oDddbbo',
        '...oDddbo.',
        '...oDDdbo.',
        '..ooDDbo..',
        '..oDDoo...',
        '..ooo.....'
      ],
      hm
    )
  } else if (st === 'studio_bun') {
    // Plump high messy studio bun at top-right (x: 41..54, y: 4..15) pierced by gleaming stylus!
    drawSprite(
      g,
      40,
      4,
      [
        '....ooooo...O..',
        '..oohhhhho.OjO.',
        '.ohSSbbbhhOjO..',
        '.ohbbbbbhhjO...',
        'obbbbbbddjO....',
        'obbbdddddO.....',
        'ojbdddddo......',
        'jOoooooo.......'
      ],
      hm
    )
    // Soft nape hair wisps
    drawSprite(g, 24, 33, ['oo.', 'obo', '.oo'], hm)
    drawSprite(g, 49, 33, ['.oo', 'obo', 'oo.'], hm)
  } else if (st === 'side_braid') {
    // Soft back hair + diagonal woven pixel braid resting down right shoulder (x: 46..54, y: 29..50)!
    for (let y = 26; y <= 42; y++) {
      setPx(g, 25, y, hm.o)
      setPx(g, 51, y, hm.o)
      for (let x = 26; x <= 50; x++) setPx(g, x, y, hm.d)
    }
    // Clean 2x2 interlocking woven pixel braid resting down right shoulder (x: 46..53, y: 29..46)!
    drawSprite(
      g,
      46,
      29,
      [
        '.ooooo.',
        'ohhbddo',
        'obbhbdo',
        'oddbhhO'.replace('O', 'o'),
        'odbhhbo',
        'ohhbddo',
        'obbhbdo',
        'oddbhhO'.replace('O', 'o'),
        'odbhhbo',
        'ohhbddo',
        '.OaaaO.',
        '..OajO.',
        '.OaooaO',
        '..obbo.',
        '...oo..'
      ],
      hm
    )
  } else if (st === 'wolf_cut') {
    // Shaggy fluffy wolf-cut with outward-flicking pixel tips around shoulders!
    drawSprite(
      g,
      22,
      29,
      [
        '...ooo',
        '..obbo',
        '.obdbo',
        'obddo.',
        '.ooDo.',
        '..obbo',
        '.obdo.',
        '..oo..'
      ],
      hm
    )
    drawSprite(
      g,
      49,
      29,
      [
        'ooo...',
        'obbo..',
        'obhbo.',
        '.obhbo',
        '.odboo',
        'obhbo.',
        '.odbo.',
        '..oo..'
      ],
      hm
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
    drawSprite(
      g,
      36,
      4,
      [
        '....oooo.',
        '..oohhhho',
        '.ohSShoo.',
        '.ohho....',
        'obho.....',
        'obbo.....',
        '.oo......'
      ],
      hm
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
  const crownRows = [
    '......ooooooooooooooo......',
    '....oohhhhhhhhhhhhhhhoo....',
    '...ohhhbbbbbbbbbbbbbhhho...',
    '..ohbbSSShhSSSSShhSSSbbho..',
    '..obbhbbbSSbbbbbSSbbbhhbo..',
    '.obbbbbbbbbbbbbbbbbbbbbbbo.',
    '.obbbbbbbbbbbbbbbbbbbbbbbo.',
    '.odbbbbbbbbbbbbbbbbbbbbddo.'
  ]
  drawSprite(g, 25, 10, crownRows, hm)

  // Hair-style specific curved pixel bangs (organic staggered 2-3px locks, NEVER sawtooth!)
  if (st === 'hime_cut') {
    // Silky blunt princess fringe + squared cheek-hugging hime locks!
    drawSprite(
      g,
      26,
      17,
      [
        'obbbbdbbbbbdbbbbbbdbbbbo',
        'obbb.dbbbb.dbbbbb.dbbbbo',
        'obb..oobb..oobbb..oobbbo'
      ],
      hm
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
    drawSprite(
      g,
      26,
      17,
      [
        'obbbhbbbbbbbbbhbbbbbbbbo',
        'obbb..bbbbhbb..hbbbbbbbo',
        'obb....oo..bb....ooobbbo',
        'ob.........o.........obo'
      ],
      hm
    )
    drawSprite(g, 25, 20, ['obbo', 'obbo', 'obdo', 'obdo', '.odo', '.odo', '..oo'], hm)
    drawSprite(g, 46, 20, ['obho', 'obho', 'obho', 'obbo', 'obbo', 'odbo', '.odo', '..oo'], hm)
  } else if (st === 'wolf_cut' || st === 'pixie_ahoge') {
    // Dynamic wispy feathered bangs framing brows
    drawSprite(
      g,
      26,
      17,
      [
        'obbhbbhbbhbbhbbhbbhbbbbo',
        'obb.bb.bb..bb.bb.bb.bbbo',
        'ob..o..b....b..o..b..bbo',
        'o......o....o.....o...oo'
      ],
      hm
    )
    if (st === 'wolf_cut') {
      drawSprite(g, 25, 20, ['obbo', 'obdo', 'obdo', '.obo', '.odo', '..oo'], hm)
      drawSprite(g, 46, 20, ['obho', 'obho', 'obbo', 'obbo', 'odbo', '.oo.'], hm)
    } else {
      drawSprite(g, 46, 20, ['obho', 'obbo', 'odbo', '.oo.'], hm)
    }
  } else {
    // Classic lush curved studio-anime locks + center delicate wisp (twin_tails, high_ponytail, studio_bun, side_braid, half_up_ribbon)
    drawSprite(
      g,
      26,
      17,
      [
        'obbbhbbbbdbbbhbbbbdbbbbo',
        'obbb.bbb.dbbb.bbb.dbbbbo',
        'obb..oob..obb..oo..obbbo',
        'ob.........o.........obo'
      ],
      hm
    )
    // Soft cheek-framing sidelocks curving inward gently near chin
    drawSprite(g, 25, 20, ['obbo', 'obbo', 'obdo', 'obdo', 'obdo', '.odo', '.odo', '..oo'], hm)
    drawSprite(g, 46, 20, ['obho', 'obho', 'obho', 'obbo', 'obbo', 'odbo', 'odbo', '.oo.'], hm)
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
      [
        'O.OwwwwwwwO.O',
        'OUIwOaaaOwIUO',
        'OUUOwOaOwOUUO',
        '.OUwOaaaOwUO.',
        '..OUOaaaOUO..',
        '...OOaaaOO...',
        '....OaaaO....',
        '....OaaaO....',
        '.....OaO.....'
      ].map(r => r.replace(/I/g, 'U')),
      wm
    )
    // Gold lapel badge
    setPx(g, 45, 43, pal.jewel)
    setPx(g, 46, 43, pal.jewel)
  } else if (wType === 'cyber_hoodie') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(
      g,
      30,
      37,
      [
        '..OOOOOOOOOOOOO..',
        '.OUUUUUUUUUUUUUO.',
        'OUUvvvvvvvvvvvUUO',
        '.OOUUUUUUUUUUUOO.',
        '...OwwOOOOOwwO...',
        '...OwO.....OwO...',
        '...OwO.....OwO...',
        '...OaO.....OaO...'
      ],
      wm
    )
    // Neon cyber shoulder piping
    for (let y = 41; y <= 48; y++) {
      setPx(g, 29, y, pal.accentHi)
      setPx(g, 48, y, pal.accentHi)
    }
  } else if (wType === 'cozy_cardigan') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(
      g,
      32,
      38,
      [
        'O.OwwwwwwwO.O',
        '.OWwwOawOwwWO',
        '..OWwaaaawWO.',
        '...OwwjwwO...',
        '...OvwwwvO...',
        '....OwwwO....',
        '....OvwwO....',
        '.....OwO.....'
      ],
      wm
    )
  } else if (wType === 'street_bomber') {
    fillBase(pal.outfit, pal.outfitDeep)
    // Contrast raglan dark sleeves
    for (let y = 40; y <= 49; y++) {
      fillRect(g, 27, y, 5, 1, pal.outfitDeep)
      fillRect(g, 46, y, 5, 1, pal.outfitDeep)
    }
    drawSprite(
      g,
      32,
      38,
      [
        'OvvvvvvvvvvvO',
        'OAAAAAAAAAAA0'.replace('0', 'O'),
        '.OvvvvvvvvvO.',
        '......j......',
        '......j......',
        '......j......',
        '......j......',
        '......j......'
      ],
      wm
    )
  } else if (wType === 'lab_turtleneck') {
    fillBase(WORKSTATION_SURFACE.shirtWhite, WORKSTATION_SURFACE.shirtShade)
    drawSprite(
      g,
      33,
      37,
      [
        '.OOOOOOOOO.',
        '.OVVVVVVVO.',
        'OWOVVVVVOWO',
        'OWOVVVVVOWO',
        '.OWOVVVOWO.',
        '.OWOVVVOWO.',
        '..OOVVVOO..',
        '..OOVVVOO..'
      ],
      wm
    )
    // Chest pocket + colored pen
    fillRect(g, 44, 44, 4, 3, WORKSTATION_SURFACE.shirtShade)
    setPx(g, 45, 43, pal.accent)
    setPx(g, 45, 44, pal.accent)
  } else if (wType === 'knit_beret_sweater') {
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(
      g,
      31,
      38,
      [
        '.OOOOOOOOOOOOO.',
        'OUUUUUUUUUUUUUO',
        '.OjjjjjjjjjjjO.',
        '..OOOOOOOOOOO..'
      ],
      wm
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
    drawSprite(
      g,
      31,
      39,
      [
        'OaaO.......OaaO',
        'OajO.......OajO',
        'OaaODDDDDDDOaaO',
        '.OO..OOOOO..OO.'
      ],
      wm
    )
  } else if (wType === 'rolled_vest_shirt') {
    fillBase(WORKSTATION_SURFACE.shirtWhite, WORKSTATION_SURFACE.shirtShade)
    for (let y = 39; y <= 49; y++) {
      fillRect(g, 32, y, 14, 1, pal.outfit)
      setPx(g, 32, y, CORE_INK.masterInk)
      setPx(g, 45, y, CORE_INK.masterInk)
    }
    drawSprite(
      g,
      34,
      38,
      [
        'OwwwwwwwO',
        '.OwwawwO.',
        '..Owawo..'.replace('o', 'O'),
        '...OaO...',
        '....j....',
        '....u....',
        '....j....'
      ],
      wm
    )
  } else {
    // tactical_trench
    fillBase(pal.outfit, pal.outfitLo)
    drawSprite(
      g,
      30,
      38,
      [
        'OUUODDDDDOUUO',
        'OUUUDDDDDUUUO',
        '.OUUODDDDUUO.',
        '..OUUODDUUO..',
        '...OOjOOjOO..',
        '.....uOOu....'
      ],
      wm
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
      drawSprite(g, 28, 22, ['.fffff.', 'fw....f', 'f.....f', 'f.....f', 'f.....f', '.fffff.'], gm)
      drawSprite(g, 37, 22, ['.ffffff.', 'fw.....f', 'f......f', 'f......f', 'f......f', '.ffffff.'], gm)
      fillRect(g, 35, 24, 2, 1, fr)
      if (shape === 'scholar') fillRect(g, 44, 13, 2, 2, am.j)
    } else if (shape === 'cat') {
      drawSprite(g, 28, 22, ['fffffff', 'fw....f', 'f.....f', 'f.....f', '.fffff.'], gm)
      drawSprite(g, 37, 22, ['ffffffff', 'fw.....f', 'f......f', 'f......f', '.ffffff.'], gm)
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
      drawSprite(g, 28, 22, ['fffffff', 'fw....f', 'f.....f', 'f.....f', '.fffff.'], gm)
      drawSprite(g, 37, 22, ['ffffffff', 'fw.....f', 'f......f', 'f......f', '.ffffff.'], gm)
      fillRect(g, 35, 24, 2, 1, fr)
      if (shape === 'hud') fillRect(g, 39, 21, 3, 1, am.g)
    }
  }

  switch (acc) {
    case 'crown':
      drawSprite(
        g,
        32,
        4,
        [
          '.....O.....',
          '.O..OgO..O.',
          'OgO.OgO.OgO',
          'OggOgggOggO',
          'OggGgjgGggO',
          'OGGGGGGGGGO',
          '.OOOOOOOOO.'
        ],
        am
      )
      break
    case 'star_halo':
      drawSprite(g, 35, 3, ['...O...', '..OjO..', '.OjJjO.', 'OjjJjjO', '.OjJjO.', '..OjO..', '...O...'], am)
      fillRect(g, 30, 9, 5, 1, am.g)
      fillRect(g, 42, 9, 5, 1, am.g)
      break
    case 'captain_star':
      drawSprite(g, 41, 11, ['..O..', '.OjO.', 'OjjjO', '.OjO.', 'O...O'], am)
      break
    case 'thin_glasses':
      drawGlasses('thin')
      break
    case 'chess_pin':
      drawSprite(g, 41, 9, ['O.O.O', 'OjOjO', 'OjjjO', 'OaaaO', '.OOO.'], am)
      break
    case 'dual_clips':
      fillRect(g, 41, 14, 5, 2, am.a)
      fillRect(g, 42, 17, 4, 2, am.j)
      break
    case 'code_clip':
      drawSprite(g, 40, 13, ['OAAAAAO', 'ODjDjDO', 'OAAAAAO'], am)
      break
    case 'beret_stylus':
      // Deep berry-contrast artist beret tilted cleanly across left crown so sakura bun shines on right!
      drawSprite(
        g,
        24,
        6,
        [
          '......O.......',
          '...OOOOOOO....',
          '.OOuuuuuuOO...',
          'OuuUuuuuuuuO..',
          'OuuuuuuuuuuOO.',
          '.OOOOOOOOOO...'
        ],
        { ...am, u: pal.outfit, U: pal.outfitHi }
      )
      break
    case 'quill_pin':
      // Tucked neatly into right side-hair (never sticking high like a broken antenna!)
      drawSprite(g, 43, 12, ['...OO', '..Ojj', '.OjaO', 'OjaO.', 'OO...'], am)
      break
    case 'check_glasses':
      drawGlasses('half')
      drawSprite(g, 43, 12, ['.OOO.', 'OeeeO', 'OeweO', 'OeeeO', '.OOO.'], am)
      break
    case 'rect_glasses':
      drawGlasses('rect')
      break
    case 'cyber_horns':
      drawSprite(g, 28, 6, ['.OO.', 'OaaO', 'OjaO', '.OaO', '..OO'], am)
      drawSprite(g, 44, 6, ['.OO.', 'OaaO', 'OajO', 'OaO.', 'OO..'], am)
      break
    case 'loupe_clip':
      drawSprite(g, 40, 13, ['.OOO.', 'OjlJO', 'OlllO', 'OjjjO', '.OOO.'], am)
      fillRect(g, 45, 15, 3, 1, am.R)
      break
    case 'visor_shield':
      // Crisp opaque neon visor trim + shield emblem (zero semi-transparent forehead smudge!)
      fillRect(g, 29, 14, 17, 1, am.A)
      fillRect(g, 30, 15, 3, 1, am.c)
      drawSprite(g, 44, 13, ['OOO', 'OjO', '.O.'], am)
      break
    case 'bolt_pins':
      drawSprite(g, 41, 11, ['..OO', '.OjO', 'OjjO', '.OjO', 'OO..'], am)
      drawSprite(g, 28, 12, ['.OO', 'OAO', '.O.'], am)
      break
    case 'aviator_goggles':
    case 'foundry_goggles':
      drawSprite(
        g,
        28,
        10,
        [
          '.OOOOO...OOOOO.',
          'ODwjjDO.ODwjjDO',
          'ODjjjDODODjjjDO',
          'ODjjjDO.ODjjjDO',
          '.OOOOO...OOOOO.'
        ],
        am
      )
      break
    case 'scholar_glasses':
      drawGlasses('scholar')
      break
    case 'round_glasses':
      drawGlasses('round')
      break
    case 'comms_ear':
      drawSprite(g, 40, 25, ['.......OO', '......ODAO', '.....R.OO', 'cRRRR....'], am)
      break
    case 'hud_glasses':
      drawGlasses('hud')
      break
    case 'satin_bow':
      drawSprite(g, 41, 11, ['OO..OO', 'OaOOaO', 'OajjaO', 'OAOOAO', 'OO..OO'], am)
      break
    case 'leaf_pin':
      drawSprite(g, 41, 13, ['..OOO', '.OAAO', 'OjAO.', '.OO..'], am)
      break
    case 'pen_accent':
      // Sleek stylist fountain-pen tucked cleanly into right crown hair!
      drawSprite(g, 42, 13, ['...OO', '..OjO', '.OjO.', 'OjO..', 'OO...'], am)
      break
    case 'cat_glasses':
      drawGlasses('cat')
      break
    case 'prism_rings':
      drawSprite(g, 42, 11, ['.O.', 'OjO', '.O.'], am)
      drawSprite(g, 29, 12, ['.O.', 'OAO', '.O.'], am)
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

// ── Master Character Layer Builder (Shared Contract with pixel_workstation_anim.mjs) ──

export function buildCharacterLayers({ persona, pal, animState = 'standby', idleVariant = 'coffee' }) {
  const p = persona || getMemberPersona('coder')
  const palette = pal || getAvatarPalette(p.role, p.variantId)
  const st = MASCOT_STATES.includes(animState) ? animState : 'standby'
  let expr = STATE_EXPR[st] || STATE_EXPR.standby

  // Cozy Standby expressions: gentle downward phone glance, joyful ^_^ music eyes!
  if (st === 'standby' && idleVariant === 'phone') {
    expr = { ...expr, gaze: [0, 1], blush: 'warm' }
  } else if (st === 'standby' && idleVariant === 'music') {
    expr = { ...expr, eyes: 'happy', brow: 'cheerful', mouth: 'cheerful', blush: 'warm' }
  }

  return {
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
  }
}

// ── 64x64 Crisp Pixel-Art Workstation, Props, 11 States & WAAPI Rig ─────────
const { buildWorkstationLayers, createReactPixelMascot, attachPixelMascotWaapi } = (() => {
  const MascotCore = {
    normalizeAvatarRole,
    getMemberPersona,
    getPersonaMeta,
    getAvatarPalette,
    resolveAvatarAnimState,
    resolveIdleVariant,
    buildCharacterLayers
  }
/**
 * Hermes Swarm — True 64x64 HD Pixel-Art Workstation, Props, 11 Living States,
 * 3 Cozy Alive Standby Vignettes (coffee / phone / music) & WAAPI Choreography Engine.
 *
 * Strictly integer 64x64 pixel grid -> horizontal-run crispEdges <path d="M x y h w v 1 h -w z"/>
 * Zero Bezier curves · Zero #hex · 100% rgb()/rgba() · Zero plugin_validate_desktop hazards.
 */



// ── Shared integer pixel grid + horizontal-run SVG path compiler ────────────

function createGrid64() {
  return Array.from({ length: PX_SIZE }, () => new Array(PX_SIZE).fill(null))
}

function px(grid, x, y, color) {
  const xi = x | 0
  const yi = y | 0
  if (!color || xi < 0 || yi < 0 || xi >= PX_SIZE || yi >= PX_SIZE) return
  grid[yi][xi] = color
}

function rect(grid, x, y, w, h, color) {
  if (!color || w <= 0 || h <= 0) return
  const x0 = Math.max(0, x | 0)
  const y0 = Math.max(0, y | 0)
  const x1 = Math.min(PX_SIZE, (x | 0) + (w | 0))
  const y1 = Math.min(PX_SIZE, (y | 0) + (h | 0))
  for (let yy = y0; yy < y1; yy++) {
    const row = grid[yy]
    for (let xx = x0; xx < x1; xx++) row[xx] = color
  }
}

function hline(grid, x, y, w, color) {
  rect(grid, x, y, w, 1, color)
}

function vline(grid, x, y, h, color) {
  rect(grid, x, y, 1, h, color)
}

function stamp(grid, x0, y0, rows, cmap) {
  for (let dy = 0; dy < rows.length; dy++) {
    const line = rows[dy]
    const yy = (y0 | 0) + dy
    if (yy < 0 || yy >= PX_SIZE) continue
    for (let dx = 0; dx < line.length; dx++) {
      const ch = line[dx]
      if (ch === '.' || ch === ' ') continue
      const col = cmap[ch]
      if (!col) continue
      const xx = (x0 | 0) + dx
      if (xx >= 0 && xx < PX_SIZE) grid[yy][xx] = col
    }
  }
}

function compileGridToPaths(grid) {
  const byColor = new Map()
  for (let y = 0; y < PX_SIZE; y++) {
    const row = grid[y]
    for (let x = 0; x < PX_SIZE; ) {
      const col = row[x]
      if (!col) {
        x++
        continue
      }
      let end = x + 1
      while (end < PX_SIZE && row[end] === col) end++
      const w = end - x
      const seg = `M${x} ${y}h${w}v1h-${w}z`
      const prev = byColor.get(col)
      if (prev) prev.push(seg)
      else byColor.set(col, [seg])
      x = end
    }
  }
  const out = []
  for (const [fill, segs] of byColor.entries()) {
    out.push({ d: segs.join(''), fill })
  }
  return out
}

// ── Hue-shifted workstation & surface color constants (from palette_bible.json) ─

const WS = {
  ink: 'rgb(28,17,44)',
  softInk: 'rgba(50,32,74,0.62)',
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
  loupeGlass: 'rgba(142,236,255,0.44)',
  loupeWood: 'rgb(122,74,56)',
  cardBgTop: 'rgb(22,20,38)',
  cardBgMid: 'rgb(17,19,33)',
  wallShelf: 'rgb(34,36,58)'
}

function parseRgbTuple(str, fallback = [96, 196, 255]) {
  if (Array.isArray(str) && str.length >= 3) return [str[0] | 0, str[1] | 0, str[2] | 0]
  const m = String(str || '').match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i)
  if (!m) return fallback
  return [+m[1], +m[2], +m[3]]
}

function rgb(t, a) {
  return a != null
    ? `rgba(${Math.round(t[0])},${Math.round(t[1])},${Math.round(t[2])},${a})`
    : `rgb(${Math.round(t[0])},${Math.round(t[1])},${Math.round(t[2])})`
}

function mix(a, b, k) {
  return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k]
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
  const g = createGrid64()
  // Crisp twilight studio room backdrop (top wall -> lower horizon)
  rect(g, 0, 0, 64, 24, WS.cardBgTop)
  rect(g, 0, 24, 64, 23, WS.cardBgMid)
  // Subtle ambient role-tinted back-wall light strip & soft pixel bokeh bands
  const tintTop = animState === 'blocked' ? 'rgba(246,88,108,0.14)' : accent.glow16
  const tintRim = animState === 'blocked' ? 'rgba(250,176,56,0.28)' : accent.glow28
  rect(g, 0, 0, 64, 6, tintTop)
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
  const g = createGrid64()

  // Desk surface (y: 47..63) + stitched desk mat (x: 5..62, y: 49..62)
  hline(g, 0, 47, 64, WS.deskRim)
  rect(g, 0, 48, 64, 15, WS.deskTop)
  hline(g, 0, 63, 64, WS.deskEdge)
  // Desk mat with subtle 1px highlight stitch
  rect(g, 5, 49, 57, 13, WS.deskMat)
  hline(g, 6, 49, 55, WS.deskMatRim)
  vline(g, 5, 50, 11, WS.deskMatRim)
  // Monitor bounce reflection along desk top rim under screen
  const rimGlow = animState === 'blocked' ? 'rgba(250,176,56,0.52)' : animState === 'standby' ? accent.glow28 : accent.glow44
  hline(g, 3, 47, 22, rimGlow)
  hline(g, 4, 48, 19, animState === 'blocked' ? 'rgba(246,88,108,0.22)' : accent.glow16)

  // Monitor stand (x: 6..18, y: 42..47)
  rect(g, 10, 42, 5, 4, WS.bezelDark)
  vline(g, 14, 42, 4, WS.bezelMid)
  vline(g, 10, 42, 4, WS.ink)
  rect(g, 6, 46, 13, 2, WS.bezelMid)
  hline(g, 7, 46, 11, WS.bezelHi)
  hline(g, 6, 47, 13, WS.ink)
  px(g, 6, 46, WS.ink)
  px(g, 18, 46, WS.ink)

  // Large Left 3/4 OLED Monitor Bezel (x: 2..23, y: 14..42)
  // Outer sel-out rounded corners
  rect(g, 3, 14, 19, 1, WS.ink)
  rect(g, 3, 42, 19, 1, WS.ink)
  vline(g, 2, 15, 27, WS.ink)
  vline(g, 23, 15, 27, WS.ink)
  // Bezel body + angled 3/4 right depth panel (x: 21..22)
  rect(g, 3, 15, 20, 27, WS.bezelDark)
  hline(g, 3, 15, 19, WS.bezelMid)
  vline(g, 3, 15, 26, WS.bezelMid)
  vline(g, 21, 15, 26, WS.bezelHi)
  vline(g, 22, 15, 26, WS.bezelMid)
  hline(g, 3, 40, 19, WS.bezelMid)
  hline(g, 3, 41, 19, WS.bezelDark)
  // Bright top-right bezel specular catchlight
  px(g, 21, 15, WS.bezelRim)
  px(g, 21, 16, WS.bezelRim)
  px(g, 20, 15, WS.bezelHi)
  // Inner screen recess (x: 4..20, y: 16..39 -> 17x24 OLED glass!)
  rect(g, 4, 16, 17, 24, WS.screenVoid)
  // Tiny power status LED on bottom bezel (x: 19..20, y: 41)
  const ledCol =
    animState === 'blocked'
      ? WS.amber
      : animState === 'done'
        ? WS.emerald
        : animState === 'standby'
          ? WS.violetSoft
          : WS.emerald
  px(g, 19, 41, ledCol)
  px(g, 20, 41, animState === 'standby' ? WS.bezelMid : WS.emeraldHi)

  // Ergonomic Pixel Mouse (x: 52..61, y: 52..60)
  stamp(g, 52, 52, [
    '..oooooo..',
    '.oHHhshho.',
    'oHHhwwhBBo',
    'oHHhwwhBBo',
    'oBBssssBBo',
    'oBBBBBBBBo',
    'oBSSSSSSBo',
    '.oSSSSSSo.',
    '..oooooo..'
  ], {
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
  const g = createGrid64()
  const isBlocked = animState === 'blocked'
  const isStandby = animState === 'standby'
  const keyAccent = isBlocked ? WS.amber : isStandby ? accent.mid : accent.bright
  const keyAccentHi = isBlocked ? WS.amberHi : isStandby ? accent.bright : accent.hi
  const rgbStrip = isBlocked ? WS.coral : isStandby ? accent.glow44 : accent.bright
  const rgbSpill = isBlocked ? 'rgba(246,88,108,0.28)' : isStandby ? accent.glow16 : accent.glow28

  // Angled sculpted aluminum keyboard frame (x: 8..50, y: 49..61)
  hline(g, 9, 49, 41, WS.ink)
  rect(g, 8, 50, 43, 11, WS.ink)
  rect(g, 9, 50, 41, 10, WS.keyChassis)
  hline(g, 9, 50, 41, WS.keyChassisHi)
  // Inner keycap well shadow
  rect(g, 10, 51, 39, 8, WS.deskEdge)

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
  const base = createGrid64()
  const anim = createGrid64()

  // Subtle top glass reflection diagonal in base screen
  hline(base, 4, 16, 17, WS.screenDeep)
  px(base, 5, 16, 'rgba(255,255,255,0.12)')
  px(base, 6, 16, 'rgba(255,255,255,0.08)')

  if (animState === 'writing') {
    // IDE title dots
    px(base, 5, 17, WS.coral)
    px(base, 7, 17, WS.amber)
    px(base, 9, 17, WS.emerald)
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
    rect(anim, 4, 35, 17, 3, accent.glow28)
    rect(anim, 11, 36, 2, 2, WS.whitePure)
    hline(anim, 7, 24, 9, 'rgba(255,255,255,0.18)')
  } else if (animState === 'reading') {
    // Document header + crisp readable paragraphs
    rect(base, 5, 17, 10, 2, accent.bright)
    hline(base, 5, 20, 14, WS.whiteSoft)
    hline(base, 5, 22, 12, 'rgba(232,240,255,0.62)')
    hline(base, 5, 24, 14, WS.whiteSoft)
    rect(base, 5, 26, 2, 5, accent.bright) // Quote bar
    hline(base, 8, 27, 10, WS.cyanSoft)
    hline(base, 8, 29, 8, WS.cyanSoft)
    hline(base, 5, 33, 13, 'rgba(232,240,255,0.68)')
    hline(base, 5, 35, 11, 'rgba(232,240,255,0.52)')
    hline(base, 5, 37, 14, WS.whiteSoft)
    // Animated horizontal reading highlight bar scanning smoothly down
    rect(anim, 4, 21, 17, 3, 'rgba(114,230,255,0.34)')
    hline(anim, 4, 22, 17, 'rgba(255,255,255,0.28)')
  } else if (animState === 'searching') {
    // Search input pill at top + match hits
    rect(base, 5, 17, 15, 3, WS.bezelDark)
    hline(base, 6, 18, 9, WS.cyanSoft)
    px(base, 18, 18, accent.hi)
    hline(base, 5, 22, 13, 'rgba(232,240,255,0.45)')
    rect(base, 9, 22, 4, 1, WS.goldBright)
    hline(base, 5, 25, 14, 'rgba(232,240,255,0.45)')
    rect(base, 6, 25, 5, 1, WS.cyanSoft)
    hline(base, 5, 28, 12, 'rgba(232,240,255,0.45)')
    rect(base, 11, 28, 4, 1, WS.goldBright)
    hline(base, 5, 31, 14, 'rgba(232,240,255,0.38)')
    hline(base, 5, 34, 10, 'rgba(232,240,255,0.38)')
    // Animated glowing radar reticle + scan sweep
    stamp(anim, 7, 23, [
      '..ccc..',
      '.c...c.',
      'c..w..c',
      'c.www.c',
      'c..w..c',
      '.c...c.',
      '..ccc..'
    ], { c: WS.cyanSoft, w: WS.whitePure })
    hline(anim, 4, 26, 17, 'rgba(114,230,255,0.32)')
  } else if (animState === 'running') {
    // Live emerald terminal >_ prompt + output + progress bar
    stamp(base, 5, 17, [
      'g.....',
      '.g....',
      '..g...',
      '.g....',
      'g..ggg'
    ], { g: WS.emerald })
    hline(base, 12, 19, 7, WS.whiteSoft)
    hline(base, 5, 23, 12, 'rgba(64,226,156,0.52)')
    hline(base, 5, 25, 14, WS.cyanSoft)
    // Progress bar trough at y=36..37
    rect(base, 5, 36, 15, 2, WS.bezelDark)
    rect(base, 5, 36, 10, 2, WS.emerald)
    // Animated 5-bar live equalizer / build waveform (y: 28..34)
    rect(anim, 6, 30, 2, 5, WS.emerald)
    rect(anim, 9, 28, 2, 7, WS.emeraldHi)
    rect(anim, 12, 31, 2, 4, WS.cyanSoft)
    rect(anim, 15, 27, 2, 8, WS.emerald)
    rect(anim, 18, 29, 2, 6, WS.emeraldHi)
    rect(anim, 15, 36, 3, 2, WS.emeraldHi)
  } else if (animState === 'thinking') {
    // Deep neural constellation nodes connected by dotted lines
    px(base, 8, 21, WS.violetSoft)
    px(base, 10, 23, 'rgba(194,148,255,0.5)')
    px(base, 12, 25, 'rgba(194,148,255,0.5)')
    px(base, 15, 22, accent.bright)
    px(base, 14, 24, 'rgba(114,230,255,0.5)')
    px(base, 11, 29, 'rgba(194,148,255,0.5)')
    px(base, 9, 31, 'rgba(194,148,255,0.5)')
    px(base, 15, 30, 'rgba(114,230,255,0.5)')
    // Nodes
    rect(base, 6, 19, 3, 3, WS.violetDeep)
    px(base, 7, 20, WS.violetSoft)
    rect(base, 15, 20, 3, 3, accent.mid)
    px(base, 16, 21, accent.hi)
    rect(base, 7, 32, 3, 3, accent.mid)
    px(base, 8, 33, WS.cyanSoft)
    rect(base, 15, 32, 3, 3, WS.violetDeep)
    px(base, 16, 33, WS.violetSoft)
    // Animated central glowing neural core + orbit sparks
    rect(anim, 11, 26, 3, 3, accent.bright)
    px(anim, 12, 27, WS.whitePure)
    px(anim, 12, 24, WS.goldBright)
    px(anim, 12, 30, WS.goldBright)
    px(anim, 9, 27, WS.cyanSoft)
    px(anim, 15, 27, WS.cyanSoft)
  } else if (animState === 'waiting_tool') {
    // Calm pixel hourglass + orbital ring
    stamp(base, 8, 21, [
      'rrrrrrrrr',
      '.rgggggr.',
      '..rgggr..',
      '...rgr...',
      '....r....',
      '...r.r...',
      '..r.a.r..',
      '.r.aaa.r.',
      'rrrrrrrrr'
    ], { r: WS.bezelRim, g: WS.cyanSoft, a: WS.amber })
    // Animated falling sand + orbital dots
    px(anim, 12, 25, WS.amberHi)
    px(anim, 12, 26, WS.amber)
    px(anim, 7, 19, accent.hi)
    px(anim, 17, 19, accent.bright)
    px(anim, 17, 33, accent.hi)
    px(anim, 7, 33, accent.bright)
    hline(anim, 7, 35, 11, accent.glow44)
  } else if (animState === 'coordinating') {
    // Broadcast radar waves + network hub dots
    rect(base, 5, 34, 3, 3, accent.bright)
    px(base, 6, 35, WS.whitePure)
    // Concentric broadcast arcs
    stamp(base, 6, 22, [
      '......aaa..',
      '.........a.',
      '...aa.....a',
      '.....a....a',
      '.aa...a....',
      '...a..a....',
      '....a......',
      '....a......'
    ], { a: accent.glow62 })
    // Outgoing glowing pixel paper-plane pulse on monitor
    stamp(anim, 11, 18, [
      '....www',
      '..wwccw',
      'wwcccw.',
      '..wcc..',
      '...w...'
    ], { w: WS.whitePure, c: accent.bright })
    px(anim, 16, 34, WS.emerald)
    px(anim, 18, 30, WS.goldBright)
  } else if (animState === 'reviewing') {
    // 4 clean inspector checklist rows
    for (let i = 0; i < 4; i++) {
      const y = 18 + i * 5
      rect(base, 5, y, 3, 3, WS.bezelMid)
      px(base, 6, y + 1, WS.screenVoid)
      hline(base, 10, y + 1, 9, i === 3 ? 'rgba(232,240,255,0.45)' : WS.whiteSoft)
    }
    // Animated emerald check ticks lighting up!
    for (let i = 0; i < 3; i++) {
      const y = 18 + i * 5
      rect(anim, 5, y, 3, 3, WS.emeraldDark)
      px(anim, 5, y + 1, WS.emeraldHi)
      px(anim, 6, y + 2, WS.emeraldHi)
      px(anim, 7, y, WS.emeraldHi)
    }
    hline(anim, 4, 34, 17, 'rgba(64,226,156,0.34)')
  } else if (animState === 'done') {
    // Radiant celebratory emerald checkmark badge + gold stars
    rect(base, 6, 20, 13, 13, 'rgba(34,154,108,0.28)')
    hline(base, 7, 20, 11, WS.emerald)
    hline(base, 7, 32, 11, WS.emerald)
    vline(base, 6, 21, 11, WS.emerald)
    vline(base, 18, 21, 11, WS.emerald)
    stamp(base, 8, 23, [
      '........w',
      '.......wg',
      '......wg.',
      'w....wg..',
      'wg..wg...',
      '.wgwg....',
      '..gg.....'
    ], { w: WS.whitePure, g: WS.emeraldHi })
    // Animated golden sparkles around screen badge
    px(anim, 6, 17, WS.goldBright)
    px(anim, 18, 17, WS.goldBright)
    px(anim, 6, 36, WS.goldMid)
    px(anim, 18, 36, WS.goldBright)
    hline(anim, 9, 36, 7, WS.emerald)
  } else if (animState === 'blocked') {
    // Crimson alert monitor + bold amber warning triangle
    rect(base, 4, 16, 17, 24, 'rgba(168,42,64,0.28)')
    stamp(base, 7, 21, [
      '.....a.....',
      '....aAa....',
      '...aAAAa...',
      '...aA!Aa...',
      '..aAA!AAa..',
      '..aAA!AAa..',
      '.aAAA!AAAa.',
      '.aAAAAAAAa.',
      'aAAAA!AAAAa',
      'aAAAAAAAAAa',
      'aaaaaaaaaaa'
    ], { a: WS.coral, A: WS.amber, '!': WS.ink })
    // Animated alert scanlines
    hline(anim, 4, 18, 17, 'rgba(246,88,108,0.45)')
    hline(anim, 4, 36, 17, 'rgba(250,176,56,0.45)')
  } else {
    // Standby: cozy low-brightness serene aurora screensaver (ZERO $0!)
    rect(base, 4, 24, 17, 4, 'rgba(92,84,158,0.24)')
    rect(base, 4, 28, 17, 5, accent.glow16)
    hline(base, 5, 26, 12, 'rgba(148,136,226,0.34)')
    hline(base, 7, 29, 13, accent.glow28)
    hline(base, 4, 33, 11, 'rgba(114,230,255,0.20)')
    // Tiny serene twinkling pixel stars
    px(anim, 7, 19, 'rgba(255,250,236,0.72)')
    px(anim, 16, 21, jewel.hi)
    px(anim, 12, 18, 'rgba(210,232,255,0.52)')
    px(anim, 18, 35, 'rgba(255,250,236,0.48)')
  }

  return {
    screenContent: compileGridToPaths(base),
    screenAnim: compileGridToPaths(anim)
  }
}

// ── 5. Screen Glow & Directional Face Bounce Light ──────────────────────────

function buildScreenLightPaths(animState, idleVariant, accent) {
  const glow = createGrid64()
  const face = createGrid64()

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
  rect(glow, 4, 16, 17, 24, gEdge)
  vline(glow, 22, 16, 24, gMain)
  vline(glow, 23, 17, 22, gMain)
  vline(glow, 24, 18, 20, gEdge)
  vline(glow, 25, 20, 16, gEdge)
  // Soft screen reflection sheen across desk mat & keyboard left side
  rect(glow, 8, 49, 14, 3, gEdge)

  // Pass 2 P0-3: ZERO harsh x=28..29 vertical bar across left eye/bangs!
  // Let pixel_mascot.mjs handle subtle lower-jaw rim light; only emit warm upward pastel phone glow on chin!
  if (animState === 'standby' && idleVariant === 'phone') {
    rect(face, 32, 32, 8, 3, WS.phoneGlow)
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
    rect(g, cx - 2, cy - 2, 5, 5, WS.ink)
  }
  // Sleeve base + upper highlight + lower shade
  for (const [cx, cy] of pts) {
    rect(g, cx - 1, cy - 1, 3, 3, outfit.sleeve)
    hline(g, cx - 1, cy - 1, 3, outfit.hi)
    hline(g, cx - 1, cy + 1, 3, outfit.shade)
  }
  // Crisp cuff band right at the wrist
  const [wx, wy] = pts[pts.length - 1]
  rect(g, wx - 1, wy - 1, 3, 3, outfit.cuff)
  if (pts.length > 2) {
    const [px1, py1] = pts[pts.length - 2]
    px(g, px1, py1, outfit.cuff)
  }
}

function paintHand(g, x, y, skin, side = 'left') {
  // Crisp grounded 6x5 pixel hand with hue-shifted skin sel-out
  if (side === 'left') {
    stamp(g, x, y, [
      '.oooo.',
      'oHBBSo',
      'oHBBSo',
      'oBSSso',
      '.oooo.'
    ], {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      s: skin.deep
    })
  } else {
    stamp(g, x, y, [
      '.oooo.',
      'oSBBHo',
      'oSBBHo',
      'osSSBo',
      '.oooo.'
    ], {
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
  stamp(g, x, y, [
    '.oooooooo.',
    'oHccccccHo',
    'oHCCCCCCCo',
    'oHHAAAAAao',
    'oHHMMMMMso',
    'oHHMMMMMso',
    'oHMMMMMMso',
    '.oSSSSSSo.',
    '..oooooo..'
  ], {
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
  stamp(g, x - 2, y + 2, [
    'oo',
    'oM',
    'oS',
    'oo'
  ], { o: WS.ink, M: WS.ceramicMug, S: WS.ceramicShade })
  // Right fingers wrapping warm ceramic side
  stamp(g, x + 7, y + 3, [
    'oooo',
    'oHBc',
    'oHBc',
    'oSsc',
    'oooo'
  ], { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
  if (twoHanded) {
    // Cozy second hand cradling mug base from left
    stamp(g, x - 1, y + 5, [
      'oooo',
      'cHBo',
      'cSso',
      'oooo'
    ], { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
  }
}

function buildHandsAndProps(animState, idleVariant, skin, outfit, accent, jewel) {
  const gPoseA = createGrid64()
  const gPoseB = createGrid64()
  const gAction = createGrid64()
  const gSparks = createGrid64()
  const gHeadphones = createGrid64()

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
    px(gSparks, 17, 49, accent.hi)
    px(gSparks, 19, 47, WS.whitePure)
    px(gSparks, 16, 51, accent.bright)
    px(gSparks, 33, 48, jewel.hi)
    px(gSparks, 35, 47, WS.whitePure)
    px(gSparks, 32, 50, accent.bright)
    // Pressed-key LED flash underneath keys
    hline(gSparks, 18, 56, 5, accent.glow62)
    hline(gSparks, 34, 56, 5, accent.glow62)
  }

  // Non-writing action poses + all 3 cozy alive Standby vignettes!
  if (animState === 'thinking') {
    // Unmistakable side-profile pondering hand-on-chin + continuous raised forearm!
    paintForearm(gAction, 28, 46, 32, 39, outfit)
    stamp(gAction, 31, 32, [
      '..oo....',
      '..oHo...',
      '..oHBo..',
      '.oHBBSo.',
      '.oHBBSSo',
      '..oBSSo.',
      '...occ..'
    ], {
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
    stamp(gHeadphones, 41, 22, [
      '......ooo.',
      '.....oAAo.',
      '.....oMwo.',
      '.....oAAo.',
      '......ooo.',
      '....oo....',
      '..oo......',
      '.cW.......'
    ], {
      o: WS.ink,
      M: WS.bezelMid,
      A: accent.bright,
      w: WS.whitePure,
      c: accent.bright,
      W: WS.cyanSoft
    })
    // Warm expressive gesturing left hand + continuous raised forearm!
    paintForearm(gAction, 28, 46, 25, 42, outfit)
    stamp(gAction, 20, 36, [
      '..oo....',
      '.oHBo...',
      'oHBBBo..',
      'oHBBSSo.',
      '.oBSSco.',
      '..occo..'
    ], {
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
    stamp(gAction, 19, 33, [
      '..ooooo..',
      '.oRRRRRo.',
      'oR..W..Ro',
      'oR.W.g.Ro',
      'oR..g..Ro',
      '.oRSSSRo.',
      '..ooMoo..',
      '....oMo..',
      '...oHBo..',
      '...oHSSo.',
      '....occ..'
    ], {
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
    px(gAction, 36, 50, WS.whitePure)
  } else if (animState === 'standby') {
    if (idleVariant === 'phone') {
      // Grounded cuffed arms cradling enlarged glowing pastel pixel smartphone (5x7 luminous screen!)
      paintForearm(gAction, 28, 46, 26, 46, outfit)
      paintForearm(gAction, 48, 46, 38, 46, outfit)
      stamp(gAction, 27, 37, [
        '.ooooooo.',
        'oRWWsssRo',
        'oSppwwwSo',
        'oSllllwSo',
        'oSmmwwwSo',
        'oSppmmmSo',
        'oSllwwwSo',
        'oSsssssSo',
        'oRBBBBBRo',
        '.ooooooo.'
      ], {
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
      stamp(gAction, 24, 43, [
        '.ooo',
        'cHBo',
        'cHBo',
        'cSso',
        '.ooo'
      ], { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
      stamp(gAction, 34, 43, [
        '.oooo',
        'oHBBc',
        'oHBSc',
        '.oSsc',
        '..ooo'
      ], { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, s: skin.deep, c: outfit.cuff })
    } else if (idleVariant === 'music') {
      // Chunky glowing studio pixel headphones with full crisp 1px dark-plum sel-out around headband & BOTH earcups!
      hline(gHeadphones, 30, 7, 17, WS.ink)
      hline(gHeadphones, 28, 8, 21, WS.ink)
      hline(gHeadphones, 29, 8, 19, WS.bezelMid)
      hline(gHeadphones, 31, 8, 15, WS.bezelHi)
      hline(gHeadphones, 35, 8, 7, WS.bezelRim)
      hline(gHeadphones, 29, 9, 19, WS.ink)
      rect(gHeadphones, 26, 9, 4, 4, WS.ink)
      rect(gHeadphones, 27, 10, 2, 3, WS.bezelMid)
      rect(gHeadphones, 47, 9, 4, 4, WS.ink)
      rect(gHeadphones, 48, 10, 2, 3, WS.bezelMid)
      rect(gHeadphones, 25, 13, 3, 8, WS.ink)
      vline(gHeadphones, 26, 13, 8, WS.bezelHi)
      rect(gHeadphones, 48, 13, 3, 8, WS.ink)
      vline(gHeadphones, 49, 13, 8, WS.bezelHi)
      // Left glowing earcup with crisp dark-plum sel-out (x:23..29, y:20..29)
      stamp(gHeadphones, 23, 20, [
        '.ooooo.',
        'oBAAAoo',
        'oBAwAoo',
        'oBAAAoo',
        'oBAAAoo',
        'oBAAAoo',
        'oBMMMoo',
        '.ooooo.'
      ], { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure })
      // Right glowing earcup with crisp dark-plum sel-out (x:47..53, y:20..29)
      stamp(gHeadphones, 47, 20, [
        '.ooooo.',
        'ooAAABo',
        'ooAwABo',
        'ooAAABo',
        'ooAAABo',
        'ooAAABo',
        'ooMMMBa',
        '.ooooo.'
      ], { o: WS.ink, B: WS.bezelDark, M: WS.bezelMid, A: accent.bright, w: WS.whitePure, a: WS.ink })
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
    stamp(gAction, 48, 29, [
      '.oo..oo.',
      'oHBo.oHo',
      'oHBo.oHo',
      'oHBo.oHo',
      '.oHBoHBo',
      '.oHBBBBo',
      '.oHBBSSo',
      '..oBSSo.',
      '..occco.'
    ], {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      c: outfit.cuff
    })
    // Grounded left mini fist-pump!
    paintForearm(gAction, 28, 46, 26, 44, outfit)
    stamp(gAction, 22, 40, [
      '.oooo.',
      'oHBBBo',
      'oHBBSo',
      '.oSSco',
      '..occo'
    ], {
      o: skin.selOut,
      H: skin.hi,
      B: skin.base,
      S: skin.shade,
      c: outfit.cuff
    })
  } else if (animState === 'blocked') {
    // Grounded startled forearms raised cleanly off keyboard!
    paintForearm(gAction, 28, 46, 25, 45, outfit)
    stamp(gAction, 21, 41, [
      '.o.o.o.',
      'oHBHBBo',
      'oHBBBSo',
      '.oBSSco',
      '..occo.'
    ], { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, c: outfit.cuff })
    paintForearm(gAction, 48, 46, 50, 45, outfit)
    stamp(gAction, 47, 41, [
      '.o.o.o.',
      'oBBHBHo',
      'oSBBBHo',
      'ocSSBo.',
      '.occo..'
    ], { o: skin.selOut, H: skin.hi, B: skin.base, S: skin.shade, c: outfit.cuff })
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
  const gSparkle = createGrid64()
  const gAlert = createGrid64()
  const gCheck = createGrid64()
  const gSteam = createGrid64()
  const gPackets = createGrid64()
  const gNotes = createGrid64()
  const gRadar = createGrid64()

  if (animState === 'thinking') {
    // Crisp 7x7 rotating pixel cog/gear + rising thought sparks (x: 50..60, y: 5..20)
    stamp(gSparkle, 53, 7, [
      '...g...',
      '.g.G.g.',
      '..GwG..',
      'gGw.wGg',
      '..GwG..',
      '.g.G.g.',
      '...g...'
    ], { g: accent.bright, G: WS.goldBright, w: WS.whitePure })
    // Thought bubble trail dots
    rect(gSparkle, 51, 16, 2, 2, accent.hi)
    px(gSparkle, 49, 19, WS.whitePure)
    // Secondary mini 4-point star sparkle
    stamp(gSparkle, 47, 5, [
      '.w.',
      'wGw',
      '.w.'
    ], { w: WS.whitePure, G: jewel.hi })
  }

  if (animState === 'searching') {
    // Floating crisp cyan pixel magnifying glass badge (x: 53..61, y: 6..14)
    stamp(gRadar, 53, 6, [
      '.cccc..',
      'cW..cc.',
      'c....c.',
      'c....c.',
      '.cccc..',
      '....cc.',
      '.....cc',
      '......c'
    ], { c: WS.cyanSoft, W: WS.whitePure })
  }

  if (animState === 'waiting_tool' || (animState === 'standby' && idleVariant === 'coffee')) {
    // Cozy brighter curling warm-white pixel steam wisps rising cleanly above ceramic mug (x: 28..36, y: 29..39)!
    stamp(gSteam, 28, 29, [
      '..s....s.',
      '.sS...sS.',
      '.SW...SW.',
      '..SS...SS',
      '..SW..SW.',
      '.sS..sS..',
      '.SS..SS..',
      '..s...s..'
    ], { W: WS.whitePure, S: WS.steamHi, s: WS.steamSoft })
  }

  if (animState === 'coordinating') {
    // Launching pixel paper-plane + glowing dotted flight trail (x: 49..62, y: 4..16)!
    stamp(gPackets, 52, 4, [
      '.......www',
      '.....wwAAw',
      '...wwAAAAw',
      '.wwAAwwAA.',
      'www..wAA..',
      '....wwA...',
      '....w.....'
    ], { w: WS.whitePure, A: accent.bright })
    // Dotted launch trail
    px(gPackets, 50, 12, accent.hi)
    px(gPackets, 48, 14, accent.glow62)
    px(gPackets, 53, 13, jewel.hi)
  }

  if (animState === 'standby' && idleVariant === 'music') {
    // Crisp floating pixel musical notes ♪ & ♫ (x: 52..62, y: 4..18 & x: 18..24, y: 5..12)!
    stamp(gNotes, 53, 5, [
      '....aaaa',
      '....a..a',
      '....a..a',
      '....a..a',
      '..wwa..a',
      '.waaawwa',
      '.waa.waa',
      '..aa..aa'
    ], { a: accent.bright, w: WS.whitePure })
    stamp(gNotes, 19, 6, [
      '..jj',
      '..j.',
      '..j.',
      'wjj.',
      'jjj.',
      '.j..'
    ], { j: jewel.bright, w: WS.whitePure })
  }

  if (animState === 'reviewing') {
    // Crisp emerald verification sparkle near loupe/monitor
    stamp(gCheck, 54, 7, [
      '..g..',
      '.gwg.',
      'gwWwg',
      '.gwg.',
      '..g..'
    ], { g: WS.emerald, w: WS.emeraldHi, W: WS.whitePure })
  }

  if (animState === 'done') {
    // Celebratory floating golden 4-point pixel stars + emerald check badge!
    stamp(gCheck, 53, 4, [
      '...y...',
      '..yWy..',
      '.yWWWy.',
      'yWWWWWg',
      '.yWWWy.',
      '..yWy..',
      '...y...'
    ], { y: WS.goldBright, W: WS.whitePure, g: WS.goldMid })
    stamp(gCheck, 24, 5, [
      '.y.',
      'yWy',
      '.y.'
    ], { y: WS.goldBright, W: WS.whitePure })
    stamp(gCheck, 57, 15, [
      '.g.',
      'gWg',
      '.g.'
    ], { g: WS.emerald, W: WS.whitePure })
    px(gCheck, 50, 11, WS.goldBright)
  }

  if (animState === 'blocked') {
    // Crisp 1px dark-plum sel-out blue anime sweat-drop shifted cleanly off hair edge (x:50..55, y:16..23)!
    stamp(gAlert, 50, 16, [
      '..oo..',
      '.oWmo.',
      'oWmmdo',
      'ommmDo',
      'omDDDo',
      '.oDDo.',
      '..oo..'
    ], { o: WS.ink, W: WS.sweatHi, m: WS.sweatMid, d: WS.sweatDeep, D: WS.sweatDeep })
    // Sharp bold 9x9 amber '!' warning triangle (x: 53..61, y: 4..12)
    stamp(gAlert, 53, 4, [
      '....o....',
      '...oAo...',
      '..oAAAo..',
      '..oAoAo..',
      '.oAAoAAo.',
      '.oAAoAAo.',
      'oAAAAAAAo',
      'oAAAoAAAo',
      'ooooooooo'
    ], { o: WS.ink, A: WS.amber })
    // Crisp crimson top/corner alert accent pixels
    px(gAlert, 57, 3, WS.coral)
    px(gAlert, 52, 12, WS.coral)
    px(gAlert, 62, 12, WS.coral)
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

function buildWorkstationLayers({
  animState = 'writing',
  idleVariant = 'coffee',
  persona = null,
  pal = null
} = {}) {
  const { skin, outfit, accent, jewel } = extractColorRamps(persona, pal)
  const backdrop = buildBackdropPaths(accent, animState)
  const deskBg = buildDeskAndMonitorShellPaths(accent, animState)
  const { screenContent, screenAnim } = buildMonitorScenePaths(animState, accent, jewel)
  const { screenGlow, faceLight } = buildScreenLightPaths(animState, idleVariant, accent)
  const keyboardFg = buildKeyboardPaths(accent, animState)
  const { poseA, poseB, poseAction, keySparks, headphonesOverlay } = buildHandsAndProps(
    animState,
    idleVariant,
    skin,
    outfit,
    accent,
    jewel
  )
  const fx = buildFxLayers(animState, idleVariant, accent, jewel)

  return {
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
    fx
  }
}

// ── Full 64x64 SVG Composition (React jsx/jsxs + Standalone HTML String) ────

function renderPathListJsx(jsx, paths, keyPrefix) {
  if (!paths || !paths.length) return null
  return paths.map((p, idx) => jsx('path', { d: p.d, fill: p.fill }, `${keyPrefix}${idx}`))
}

function resolvePersonaAndPalette(role, memberName, sessionId, palOverride) {
  const normRole =
    typeof MascotCore.normalizeAvatarRole === 'function'
      ? MascotCore.normalizeAvatarRole(role)
      : String(role || 'coder').toLowerCase()
  const persona =
    typeof MascotCore.getMemberPersona === 'function'
      ? MascotCore.getMemberPersona(normRole, memberName || '', sessionId || '')
      : typeof MascotCore.getPersonaMeta === 'function'
        ? MascotCore.getPersonaMeta(normRole)
        : { role: normRole }
  const pal =
    palOverride ||
    (typeof MascotCore.getAvatarPalette === 'function'
      ? MascotCore.getAvatarPalette(normRole, persona)
      : { bg: 'rgba(52,214,255,0.16)', bd: 'rgba(52,214,255,0.42)', fg: 'rgb(52,214,255)' })
  return { normRole, persona, pal }
}

function normalizeAnimAndIdle(animState, idleVariant, seed) {
  const st =
    typeof MascotCore.resolveAvatarAnimState === 'function'
      ? MascotCore.resolveAvatarAnimState({ activityKind: animState, state: animState })
      : String(animState || 'writing').toLowerCase()
  const iv =
    idleVariant ||
    (typeof MascotCore.resolveIdleVariant === 'function'
      ? MascotCore.resolveIdleVariant(seed || 'hermes')
      : 'coffee')
  return { st, iv }
}

function createReactPixelMascot({ jsx, jsxs, memo }) {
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
      ? { normRole: personaOverride.role || MascotCore.normalizeAvatarRole(role), persona: personaOverride, pal: palOverride || MascotCore.getAvatarPalette(role, personaOverride) }
      : resolvePersonaAndPalette(role, memberName, sessionId, palOverride)
    const { normRole, persona, pal } = resolved
    const lod = size >= 120 ? 'studio' : size >= 36 ? 'card' : 'micro'
    const { st, iv } = normalizeAnimAndIdle(animState, idleVariant, seed || sessionId || memberName || normRole)
    const ch =
      typeof MascotCore.buildCharacterLayers === 'function'
        ? MascotCore.buildCharacterLayers({ persona, pal, animState: st, idleVariant: iv })
        : {}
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
                                st === 'done' || st === 'reviewing' || st === 'blocked'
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
                          gWrap('eyes-happy', null, ch.eyesHappy, { style: { opacity: st === 'done' ? 1 : 0 } }),
                          gWrap('eyes-squint', null, ch.eyesSquint, { style: { opacity: st === 'reviewing' ? 1 : 0 } }),
                          gWrap('eyes-wide', null, ch.eyesWide, { style: { opacity: st === 'blocked' ? 1 : 0 } })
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

// ── 8. Full GPU-Only Integer-Snapped WAAPI Choreography Engine ──────────────

function hashSeed(str) {
  const s = String(str || 'hermes')
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return h >>> 0
}

function safeAnim(el, frames, opts) {
  if (!el || typeof el.animate !== 'function') return null
  try {
    return el.animate(frames, opts)
  } catch {
    return null
  }
}

function attachPixelMascotWaapi(svg, { animState = 'writing', idleVariant = 'coffee', seed = '', size = 48, includeBlink = true } = {}) {
  if (!svg || typeof svg.querySelector !== 'function') return []
  const anims = []
  const push = a => {
    if (a) anims.push(a)
  }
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
    push(
      safeAnim(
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
    push(
      safeAnim(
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
  }

  if (animState === 'writing') {
    const dStep = -(h % 320)
    const dGroove = -(h % 640)
    // Snappy 2-frame alternating pixel typing hands!
    push(
      safeAnim(
        poseA,
        [
          { opacity: 1, offset: 0, easing: 'steps(1, end)' },
          { opacity: 0, offset: 0.5, easing: 'steps(1, end)' },
          { opacity: 1, offset: 1 }
        ],
        { duration: 320, iterations: Infinity, delay: dStep }
      )
    )
    push(
      safeAnim(
        poseB,
        [
          { opacity: 0, offset: 0, easing: 'steps(1, end)' },
          { opacity: 1, offset: 0.5, easing: 'steps(1, end)' },
          { opacity: 0, offset: 1 }
        ],
        { duration: 320, iterations: Infinity, delay: dStep }
      )
    )
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'steps(1, end)' },
            { transform: 'translate3d(0, 0.5px, 0)', offset: 0.25, easing: 'steps(1, end)' },
            { transform: 'translate3d(0, 0, 0)', offset: 0.5, easing: 'steps(1, end)' },
            { transform: 'translate3d(0, 0.5px, 0)', offset: 0.75, easing: 'steps(1, end)' },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 640, iterations: Infinity, delay: dGroove }
        )
      )
      push(
        safeAnim(
          hairBack,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' },
            { transform: 'translate3d(0.4px, 0.6px, 0)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 640, iterations: Infinity, delay: dGroove - 90 }
        )
      )
      push(
        safeAnim(
          iris,
          [
            { transform: 'translate3d(-0.8px, 0, 0)', offset: 0, easing: 'steps(1, end)' },
            { transform: 'translate3d(-0.8px, 0.6px, 0)', offset: 0.68, easing: 'steps(1, end)' },
            { transform: 'translate3d(-0.8px, 0, 0)', offset: 1 }
          ],
          { duration: 1920, iterations: Infinity, delay: -(h % 1920) }
        )
      )
    }
    push(
      safeAnim(
        keySparks,
        [
          { opacity: 0.95, transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'steps(1, end)' },
          { opacity: 0.35, transform: 'translate3d(0, -1px, 0)', offset: 0.5, easing: 'steps(1, end)' },
          { opacity: 0.95, transform: 'translate3d(0, 0, 0)', offset: 1 }
        ],
        { duration: 320, iterations: Infinity, delay: dStep }
      )
    )
    push(
      safeAnim(
        screenAnim,
        [
          { opacity: 1, transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'steps(1, end)' },
          { opacity: 0.55, transform: 'translate3d(0, -2px, 0)', offset: 0.33, easing: 'steps(1, end)' },
          { opacity: 1, transform: 'translate3d(0, -4px, 0)', offset: 0.66, easing: 'steps(1, end)' },
          { opacity: 1, transform: 'translate3d(0, 0, 0)', offset: 1 }
        ],
        { duration: 960, iterations: Infinity, delay: -(h % 960) }
      )
    )
    push(
      safeAnim(
        screenGlow,
        [{ opacity: 0.78 }, { opacity: 1 }, { opacity: 0.82 }, { opacity: 0.98 }, { opacity: 0.78 }],
        { duration: 1120, iterations: Infinity, delay: -(h % 1120) }
      )
    )
    addNaturalBlink(4800)
  } else if (animState === 'thinking') {
    const dT = -(h % 2200)
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' },
            { transform: 'translate3d(0.4px, -0.5px, 0)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 2200, iterations: Infinity, delay: dT }
        )
      )
      push(
        safeAnim(
          head,
          [
            { transform: 'rotate(0deg)', offset: 0, easing: 'ease-in-out' },
            { transform: 'rotate(3deg)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'rotate(0deg)', offset: 1 }
          ],
          { duration: 2200, iterations: Infinity, delay: dT }
        )
      )
      push(
        safeAnim(
          iris,
          [
            { transform: 'translate3d(0.4px, -0.18px, 0)', offset: 0, easing: 'ease-in-out' },
            { transform: 'translate3d(0.75px, -0.25px, 0)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'translate3d(0.4px, -0.18px, 0)', offset: 1 }
          ],
          { duration: 2200, iterations: Infinity, delay: dT }
        )
      )
    }
    push(
      safeAnim(
        fxSparkle,
        [
          { opacity: 0.55, transform: 'translate3d(0, 0.5px, 0) rotate(0deg)', offset: 0 },
          { opacity: 1, transform: 'translate3d(0, -1px, 0) rotate(180deg)', offset: 0.5 },
          { opacity: 0.55, transform: 'translate3d(0, 0.5px, 0) rotate(360deg)', offset: 1 }
        ],
        { duration: 4200, iterations: Infinity, delay: -(h % 4200) }
      )
    )
    push(
      safeAnim(
        screenAnim,
        [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.45 }],
        { duration: 1800, iterations: Infinity, delay: -(h % 1800) }
      )
    )
    addNaturalBlink(4200)
  } else if (animState === 'reading' || animState === 'searching') {
    const isSearch = animState === 'searching'
    const dur = isSearch ? 1300 : 1700
    const d = -(h % dur)
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(-0.6px, 0.4px, 0)', offset: 0, easing: 'ease-in-out' },
            { transform: 'translate3d(-1px, 0.7px, 0)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'translate3d(-0.6px, 0.4px, 0)', offset: 1 }
          ],
          { duration: dur * 2, iterations: Infinity, delay: d }
        )
      )
      push(
        safeAnim(
          iris,
          isSearch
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
              ],
          { duration: dur, iterations: Infinity, delay: d }
        )
      )
    }
    push(
      safeAnim(
        screenAnim,
        isSearch
          ? [
              { transform: 'translate3d(-2px, -3px, 0)', opacity: 0.85 },
              { transform: 'translate3d(2px, 3px, 0)', opacity: 1 },
              { transform: 'translate3d(-2px, -3px, 0)', opacity: 0.85 }
            ]
          : [
              { transform: 'translate3d(0, -3px, 0)', opacity: 0.85 },
              { transform: 'translate3d(0, 9px, 0)', opacity: 0.95 },
              { transform: 'translate3d(0, -3px, 0)', opacity: 0.85 }
            ],
        { duration: dur * 1.4, iterations: Infinity, delay: d }
      )
    )
    if (fxRadar) {
      push(
        safeAnim(
          fxRadar,
          [
            { opacity: 0.55, transform: 'translate3d(0, 0, 0)' },
            { opacity: 1, transform: 'translate3d(-1px, -1px, 0)' },
            { opacity: 0.55, transform: 'translate3d(0, 0, 0)' }
          ],
          { duration: 1300, iterations: Infinity, delay: d }
        )
      )
    }
    addNaturalBlink(4500)
  } else if (animState === 'running') {
    const d = -(h % 1200)
    if (allowMicro) {
      push(
        safeAnim(
          head,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0 },
            { transform: 'translate3d(0, 0.8px, 0)', offset: 0.18 },
            { transform: 'translate3d(0, 0, 0)', offset: 0.36 },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 1800, iterations: Infinity, delay: -(h % 1800) }
        )
      )
    }
    push(
      safeAnim(
        screenAnim,
        [
          { opacity: 0.65, transform: 'translate3d(0, 1px, 0)' },
          { opacity: 1, transform: 'translate3d(0, 0, 0)' },
          { opacity: 0.72, transform: 'translate3d(0, 0.5px, 0)' },
          { opacity: 1, transform: 'translate3d(0, -0.5px, 0)' },
          { opacity: 0.65, transform: 'translate3d(0, 1px, 0)' }
        ],
        { duration: 1100, iterations: Infinity, delay: d }
      )
    )
    push(
      safeAnim(
        faceLight,
        [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }],
        { duration: 1100, iterations: Infinity, delay: d }
      )
    )
    addNaturalBlink(4600)
  } else if (animState === 'waiting_tool') {
    const dS = -(h % 2600)
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0, easing: 'ease-in-out' },
            { transform: 'translate3d(0, -0.5px, 0)', offset: 0.5, easing: 'ease-in-out' },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 3200, iterations: Infinity, delay: -(h % 3200) }
        )
      )
      push(
        safeAnim(
          poseAction,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0 },
            { transform: 'translate3d(0, -1.5px, 0)', offset: 0.42 },
            { transform: 'translate3d(0, -1.5px, 0)', offset: 0.56 },
            { transform: 'translate3d(0, 0, 0)', offset: 0.72 },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 5200, iterations: Infinity, delay: -(h % 5200) }
        )
      )
    }
    push(
      safeAnim(
        fxSteam,
        [
          { opacity: 0.2, transform: 'translate3d(0, 1.5px, 0)' },
          { opacity: 0.92, transform: 'translate3d(0.5px, -0.5px, 0)' },
          { opacity: 0.15, transform: 'translate3d(-0.5px, -2.5px, 0)' }
        ],
        { duration: 2600, iterations: Infinity, delay: dS }
      )
    )
    push(
      safeAnim(
        screenAnim,
        [{ opacity: 0.4 }, { opacity: 1 }, { opacity: 0.4 }],
        { duration: 1800, iterations: Infinity, delay: dS }
      )
    )
    addNaturalBlink(3800)
  } else if (animState === 'coordinating') {
    const dP = -(h % 1500)
    if (allowMicro) {
      push(
        safeAnim(
          poseAction,
          [
            { transform: 'translate3d(0, 0, 0)' },
            { transform: 'translate3d(0, -1px, 0)' },
            { transform: 'translate3d(0, 0, 0)' }
          ],
          { duration: 920, iterations: Infinity, delay: -(h % 920) }
        )
      )
      push(
        safeAnim(
          head,
          [{ transform: 'rotate(-1deg)' }, { transform: 'rotate(2deg)' }, { transform: 'rotate(-1deg)' }],
          { duration: 1840, iterations: Infinity, delay: -(h % 1840) }
        )
      )
    }
    push(
      safeAnim(
        fxPackets,
        [
          { opacity: 0.2, transform: 'translate3d(-2px, 2px, 0)' },
          { opacity: 1, transform: 'translate3d(0.5px, -0.5px, 0)' },
          { opacity: 0, transform: 'translate3d(3px, -3px, 0)' }
        ],
        { duration: 1500, iterations: Infinity, delay: dP }
      )
    )
    push(
      safeAnim(
        screenAnim,
        [{ opacity: 0.5 }, { opacity: 1 }, { opacity: 0.5 }],
        { duration: 1500, iterations: Infinity, delay: dP }
      )
    )
    addNaturalBlink(4200)
  } else if (animState === 'reviewing') {
    const dR = -(h % 2400)
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(-0.5px, 0, 0)' },
            { transform: 'translate3d(-0.9px, 0.5px, 0)' },
            { transform: 'translate3d(-0.5px, 0, 0)' }
          ],
          { duration: 2400, iterations: Infinity, delay: dR }
        )
      )
      push(
        safeAnim(
          poseAction,
          [
            { transform: 'translate3d(0, 0, 0)' },
            { transform: 'translate3d(-0.8px, -0.8px, 0)' },
            { transform: 'translate3d(0, 0, 0)' }
          ],
          { duration: 2400, iterations: Infinity, delay: dR }
        )
      )
    }
    push(
      safeAnim(
        screenAnim,
        [{ opacity: 0.45 }, { opacity: 1 }, { opacity: 0.85 }, { opacity: 1 }, { opacity: 0.45 }],
        { duration: 2400, iterations: Infinity, delay: dR }
      )
    )
    push(
      safeAnim(
        fxCheck,
        [{ opacity: 0.35, transform: 'scale(0.88)' }, { opacity: 1, transform: 'scale(1.08)' }, { opacity: 0.35, transform: 'scale(0.88)' }],
        { duration: 2400, iterations: Infinity, delay: dR }
      )
    )
  } else if (animState === 'standby') {
    if (idleVariant === 'music') {
      // Cozy rhythmic music head-bob + floating ♪ notes!
      const dBeat = -(h % 1160)
      if (allowMicro) {
        push(
          safeAnim(
            head,
            [
              { transform: 'translate3d(0, 0, 0) rotate(-2deg)', offset: 0, easing: 'ease-in-out' },
              { transform: 'translate3d(0, 0.8px, 0) rotate(2deg)', offset: 0.5, easing: 'ease-in-out' },
              { transform: 'translate3d(0, 0, 0) rotate(-2deg)', offset: 1 }
            ],
            { duration: 1160, iterations: Infinity, delay: dBeat }
          )
        )
        push(
          safeAnim(
            hairBack,
            [
              { transform: 'rotate(-1.5deg)' },
              { transform: 'rotate(2deg)' },
              { transform: 'rotate(-1.5deg)' }
            ],
            { duration: 1160, iterations: Infinity, delay: dBeat - 90 }
          )
        )
      }
      push(
        safeAnim(
          fxNotes,
          [
            { opacity: 0.35, transform: 'translate3d(0, 1.5px, 0)' },
            { opacity: 1, transform: 'translate3d(0.6px, -1px, 0)' },
            { opacity: 0.35, transform: 'translate3d(-0.6px, -2.5px, 0)' }
          ],
          { duration: 2320, iterations: Infinity, delay: dBeat }
        )
      )
      addNaturalBlink(4400)
    } else if (idleVariant === 'phone') {
      // Relaxed phone browsing: gentle breathing + subtle thumb scroll + warm pastel face-light pulse!
      const dPh = -(h % 2100)
      if (allowMicro) {
        push(
          safeAnim(
            body,
            [{ transform: 'translate3d(0.4px, 0, 0)' }, { transform: 'translate3d(0.4px, -0.5px, 0)' }, { transform: 'translate3d(0.4px, 0, 0)' }],
            { duration: 3600, iterations: Infinity, delay: -(h % 3600) }
          )
        )
        push(
          safeAnim(
            iris,
            [
              { transform: 'translate3d(-0.3px, 1px, 0)' },
              { transform: 'translate3d(0.2px, 1px, 0)' },
              { transform: 'translate3d(-0.3px, 1px, 0)' }
            ],
            { duration: 2100, iterations: Infinity, delay: dPh }
          )
        )
        push(
          safeAnim(
            poseAction,
            [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -0.5px, 0)' }, { transform: 'translate3d(0, 0, 0)' }],
            { duration: 2100, iterations: Infinity, delay: dPh }
          )
        )
      }
      push(
        safeAnim(
          faceLight,
          [{ opacity: 0.55 }, { opacity: 1 }, { opacity: 0.55 }],
          { duration: 2100, iterations: Infinity, delay: dPh }
        )
      )
      addNaturalBlink(4200)
    } else {
      // Default Standby 'coffee': cozy breathing, periodic warm sip, curling steam wisps, peaceful blink!
      const dB = -(h % 3800)
      if (allowMicro) {
        push(
          safeAnim(
            body,
            [{ transform: 'translate3d(0, 0, 0)' }, { transform: 'translate3d(0, -0.6px, 0)' }, { transform: 'translate3d(0, 0, 0)' }],
            { duration: 3800, iterations: Infinity, delay: dB }
          )
        )
        push(
          safeAnim(
            poseAction,
            [
              { transform: 'translate3d(0, 0, 0)', offset: 0 },
              { transform: 'translate3d(0, -1.6px, 0)', offset: 0.45 },
              { transform: 'translate3d(0, -1.6px, 0)', offset: 0.58 },
              { transform: 'translate3d(0, 0, 0)', offset: 0.74 },
              { transform: 'translate3d(0, 0, 0)', offset: 1 }
            ],
            { duration: 5600, iterations: Infinity, delay: -(h % 5600) }
          )
        )
      }
      push(
        safeAnim(
          fxSteam,
          [
            { opacity: 0.18, transform: 'translate3d(0, 1.5px, 0)' },
            { opacity: 0.88, transform: 'translate3d(0.6px, -0.5px, 0)' },
            { opacity: 0.14, transform: 'translate3d(-0.5px, -2.5px, 0)' }
          ],
          { duration: 2800, iterations: Infinity, delay: -(h % 2800) }
        )
      )
      addNaturalBlink(4800)
    }
    push(
      safeAnim(
        screenAnim,
        [{ opacity: 0.35 }, { opacity: 0.85 }, { opacity: 0.35 }],
        { duration: 3600, iterations: Infinity, delay: -(h % 3600) }
      )
    )
  } else if (animState === 'done') {
    // Celebratory V-sign bounce + sparkling golden pixel stars!
    const dD = -(h % 2200)
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(0, 0, 0)' },
            { transform: 'translate3d(0, -1px, 0)' },
            { transform: 'translate3d(0, 0, 0)' }
          ],
          { duration: 2200, iterations: Infinity, delay: dD }
        )
      )
      push(
        safeAnim(
          poseAction,
          [
            { transform: 'translate3d(0, 0, 0)' },
            { transform: 'translate3d(0, -1.2px, 0)' },
            { transform: 'translate3d(0, 0, 0)' }
          ],
          { duration: 2200, iterations: Infinity, delay: dD }
        )
      )
    }
    push(
      safeAnim(
        fxCheck,
        [
          { opacity: 0.55, transform: 'scale(0.92)' },
          { opacity: 1, transform: 'scale(1.08)' },
          { opacity: 0.55, transform: 'scale(0.92)' }
        ],
        { duration: 2000, iterations: Infinity, delay: dD }
      )
    )
  } else if (animState === 'blocked') {
    const dA = -(h % 1400)
    if (allowMicro) {
      push(
        safeAnim(
          body,
          [
            { transform: 'translate3d(0, 0, 0)', offset: 0 },
            { transform: 'translate3d(-0.8px, 0, 0)', offset: 0.06 },
            { transform: 'translate3d(0.8px, 0, 0)', offset: 0.12 },
            { transform: 'translate3d(0, 0, 0)', offset: 0.18 },
            { transform: 'translate3d(0, 0, 0)', offset: 1 }
          ],
          { duration: 2200, iterations: Infinity, delay: -(h % 2200) }
        )
      )
    }
    push(
      safeAnim(
        fxAlert,
        [
          { opacity: 0.55, transform: 'translate3d(0, 0, 0)' },
          { opacity: 1, transform: 'translate3d(0, 0.8px, 0)' },
          { opacity: 0.55, transform: 'translate3d(0, 0, 0)' }
        ],
        { duration: 1400, iterations: Infinity, delay: dA }
      )
    )
    push(
      safeAnim(
        screenAnim,
        [{ opacity: 0.35 }, { opacity: 1 }, { opacity: 0.35 }],
        { duration: 1100, iterations: Infinity, delay: dA }
      )
    )
  }

  return anims
}
  return { buildWorkstationLayers, createReactPixelMascot, attachPixelMascotWaapi }
})()

export { buildWorkstationLayers, createReactPixelMascot, attachPixelMascotWaapi }
export const createReactMascotGlyph = ({ jsx, jsxs, memo }) => createReactPixelMascot({ jsx, jsxs, memo })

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

const safeAnimate = (el, keyframes, opts) => {
  if (!el || typeof el.animate !== 'function') return null
  try {
    return el.animate(keyframes, opts)
  } catch {
    return null
  }
}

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

const syncAvPlayback = entry => {
  const hidden = typeof document !== 'undefined' && Boolean(document.hidden)
  const shouldRun = !hidden && entry.visible
  for (const a of entry.anims) {
    try {
      if (a.playState === 'finished') continue
      if (shouldRun && a.playState === 'paused') a.play()
      else if (!shouldRun && a.playState === 'running') a.pause()
    } catch {
      /* ignore */
    }
  }
}

const onAvVisibility = () => {
  for (const entry of _avTracked.values()) syncAvPlayback(entry)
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
          rec.visible = ie.isIntersecting
          syncAvPlayback(rec)
        }
      },
      { rootMargin: '40px' }
    )
  }
}

const disposeAvatarFx = () => {
  for (const rec of _avTracked.values()) {
    for (const a of rec.anims) {
      try {
        a.cancel()
      } catch {
        /* ignore */
      }
    }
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
    ensureAvObservers()
    const ambKey = `${seed || 'amb'}:ambient`
    const rec = { anims: ambientAnims, visible: true }
    _avTracked.set(ambKey, rec)
    syncAvPlayback(rec)
    return () => {
      _avTracked.delete(ambKey)
      for (const a of ambientAnims) {
        try {
          a.cancel()
        } catch {
          /* ignore */
        }
      }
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
    ensureAvObservers()
    const rec = { anims, visible: true }
    _avTracked.set(wrap, rec)
    if (_avIo) _avIo.observe(wrap)
    syncAvPlayback(rec)

    return () => {
      if (_avIo) {
        try {
          _avIo.unobserve(wrap)
        } catch {
          /* ignore */
        }
      }
      _avTracked.delete(wrap)
      for (const a of anims) {
        try {
          a.cancel()
        } catch {
          /* ignore */
        }
      }
    }
  }, [animState, idleVariant, size, animated, motionOff, motionMinimal, seed, wrapRef, svgRef, auraRef])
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
  const isAnimated = animated !== undefined ? Boolean(animated) : true
  const isLive = isAnimated && fxMode !== 'lite' && mascotMotion !== 'off' && !retired
  const wrapRef = useRef(null)
  const svgRef = useRef(null)
  const auraRef = useRef(null)
  const interactive = Boolean(onInspect || inspectData)

  useMascotAvatarWaapi(wrapRef, svgRef, auraRef, {
    animState,
    idleVariant: resolvedIdle,
    size,
    animated: isAnimated,
    seed: resolvedSeed,
    mascotMotion
  })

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

  return jsxs('span', {
    ref: wrapRef,
    role: interactive ? 'button' : undefined,
    tabIndex: interactive ? 0 : undefined,
    className: cn('hsw-avatar', `is-${norm}`, retired && 'is-retired', interactive && 'is-inspectable', className),
    'data-av-role': norm,
    'data-av-persona': persona.variantId || 'canonical',
    'data-av-state': animState,
    'data-av-idle': animState === 'standby' ? resolvedIdle : undefined,
    'data-av-live': isLive ? '1' : '0',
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
    children: [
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

