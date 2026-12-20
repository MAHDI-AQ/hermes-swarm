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

const _PERSONA_INPUT_CACHE_CAP = 512
const _PAL_CACHE_CAP = 256
const _personaByVariant = new Map()
const _personaByInput = new Map()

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

export function getMemberPersona(role = 'coder', memberName = '', sessionId = '') {
  const inputKey = `${role == null ? '' : String(role)}\u0000${memberName == null ? '' : String(memberName)}\u0000${sessionId == null ? '' : String(sessionId)}`
  const cachedInput = _lruGet(_personaByInput, inputKey)
  if (cachedInput) return cachedInput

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

  let persona = _personaByVariant.get(variantId)
  if (!persona) {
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
  const variantKey = persona.variantId || persona.role || 'coder'
  const isCanonical = _personaByVariant.get(variantKey) === persona
  const key = isCanonical
    ? variantKey
    : `${variantKey}|${(persona.outfitRgb || []).join(',')}|${(persona.accentRgb || []).join(',')}|${(persona.jewelRgb || []).join(',')}|${persona.skin && persona.skin.base}|${persona.hair && persona.hair.base}`
  const cached = _lruGet(_palCache, key)
  if (cached) return cached
  const { outfitRgb, accentRgb, jewelRgb, skin, hair, wardrobeRamp } = persona
  const pal = Object.freeze({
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
  })
  return _lruSet(_palCache, key, pal, _PAL_CACHE_CAP)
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

function parseRgbTuple(str, fallback = [96, 196, 255]) {
  if (Array.isArray(str) && str.length >= 3) return [str[0] | 0, str[1] | 0, str[2] | 0]
  const m = String(str || '').match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i)
  if (!m) return fallback
  return [+m[1], +m[2], +m[3]]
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

// ── Hoisted Pure Static 64x64 Pixel Sprite Tables ───────────────────────────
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
  ch_52: ['fffffff', 'fw....f', 'f.....f', 'f.....f', '.fffff.'],
  ch_53: ['ffffffff', 'fw.....f', 'f......f', 'f......f', '.ffffff.'],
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
  sp_07: ['R T T R', 'T 1 P T', 'T M P M', 'M B B 2', '. B B .'],
  sp_08: ['R T T R', 'T 1 P T', 'M P M 2', '. B B .'],
  sp_09: ['. R T T R .', 'T 1 1 P T T', 'M M P M M M', '. B B B 2 .'],
  sp_10: ['. R T T R .', 'T 1 1 P T T', 'T 1 1 P M M', 'M 3 B B 2 M', '. B B B B .'],
  sp_11: ['. R T T R .', 'T 1 1 P T T', 'T 1 1 P M M', 'M M B B 2 M', '. B B B B .'],
  sp_12: ['. R T T R .', 'T 1 1 P T T', 'M 1 1 P M M', '. B B B 2 .'],
  sp_13: ['......ooooooooooooooo......', '....oohhhhhhhhhhhhhhhoo....', '...ohhhbbbbbbbbbbbbbhhho...', '..ohbbSSShhSSSSShhSSSbbho..', '..obbhbbbSSbbbbbSSbbbhhbo..', '.obbbbbbbbbbbbbbbbbbbbbbbo.', '.obbbbbbbbbbbbbbbbbbbbbbbo.', '.odbbbbbbbbbbbbbbbbbbbbddo.'],
  sp_14: ['O.OwwwwwwwO.O', 'OUIwOaaaOwIUO', 'OUUOwOaOwOUUO', '.OUwOaaaOwUO.', '..OUOaaaOUO..', '...OOaaaOO...', '....OaaaO....', '....OaaaO....', '.....OaO.....']
}
