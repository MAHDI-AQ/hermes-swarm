// ── localized strings (registered via ctx.i18n.register) ───────────────────

const EN = {
  panel: {
    title: 'Hermes Swarm',
    emptyTitle: 'No active swarm run',
    emptyBody: 'Start a swarm with /swarm in chat to inspect concurrency, workspace isolation, routes, cache efficiency, living mascots, and XP telemetry here.',
    expand: 'Expand swarm cockpit',
    collapse: 'Collapse swarm cockpit',
    openSidecar: 'Open panel',
    pause: 'Pause',
    resume: 'Resume',
    resetBreaker: 'Reset Breaker',
    stop: 'Stop',
    undo: 'Undo',
    cancel: 'Cancel',
    confirmStopTitle: 'Stop active swarm run?',
    confirmStopDesc: 'Stops remaining dispatched work while preserving completed packets and spilled artifacts.',
    confirmUndoTitle: 'Undo integrated swarm changes?',
    confirmUndoDesc: 'Rolls back the workspace changes applied by this swarm run using the saved undo backup.',
    report: 'Report',
    historyShow: 'History & Artifacts',
    historyHide: 'Hide History & Artifacts',
    handover: 'Handover',
    proofCapsule: 'Proof Capsule',
    proof: 'Proof',
    outboxTitle: n => `Action Outbox (${n} pending)`,
    approve: 'Approve',
    dismiss: 'Dismiss',
    approveAll: 'Approve All',
    dismissAll: 'Dismiss All',
    noPastRuns: 'No past runs recorded yet.',
    decidedOutbox: list => `Decided outbox: ${list}`,
    artifactMissing: (kind, id) => `Artifact (${kind}) not found for ${id}`,
    errorBoundaryTitle: 'Cockpit panel crashed unexpectedly',
    errorBoundaryRetry: 'Retry',
    controlError: 'Control request failed.',
    workersHeading: 'Workers',
    leadsHeading: 'Pyramid Leads',
    leavesHeading: 'Leaf Workers',
    spotlightHint: (live, total) => `${live} animated · ${total - live} static 60 FPS`,
    showMore: n => `Show all (${n})`,
    showLess: 'Show fewer'
  },
  scaling: {
    flat: 'Flat',
    pyramid: 'Pyramid',
    elastic: 'Elastic',
    workers: (active, cap) => (cap > 0 ? `${active} / ${cap} workers` : `${active} active`),
    title: 'Concurrency ceiling inherited from Hermes delegation.max_concurrent_children'
  },
  workspace: {
    gitWorktree: 'Git Worktree',
    nonGit: 'Non-Git Workspace',
    remoteScoped: 'Remote Scoped',
    healthy: 'Healthy',
    scopeWarn: 'Scope warning',
    conflicts: n => (n === 1 ? '1 conflict' : `${n} conflicts`)
  },
  route: {
    defaultLabel: 'Default',
    fallback: 'Fallback',
    refused: 'Refused',
    saved: tok => `${tok} saved`
  },
  telemetry: {
    cacheHit: pct => `Cache ${pct}`,
    yieldSaved: tok => `Yield saved ${tok} tok`,
    steps: n => `${n} steps`,
    tokensSaved: tok => `${tok} tok saved`
  },
  breaker: {
    billing: 'Billing / Quota Halt (402)',
    rateLimit: 'Rate Limit Backoff (429)',
    conflict: 'Merge Conflict Halt',
    generic: 'Circuit Breaker Tripped',
    retryIn: s => `Retry in ${s}s`
  },
  mascot: {
    state: {
      thinking: 'Thinking',
      writing: 'Writing',
      reading: 'Reading',
      searching: 'Searching',
      running: 'Running',
      waiting_tool: 'Waiting',
      coordinating: 'Coordinating',
      reviewing: 'Reviewing',
      standby: 'Standby',
      done: 'Done',
      celebrating: 'Celebrating',
      blocked: 'Blocked'
    },
    reaction: {
      '402': '402 Quota Halt',
      '429': '429 Backoff',
      conflict: 'Merge Conflict',
      error: 'Error'
    },
    idle: {
      coffee: 'Sipping coffee',
      phone: 'Checking updates',
      music: 'Listening to music'
    },
    studioTitle: name => `Mascot Studio — ${name}`,
    previewStates: 'Preview states',
    idleVignette: 'Standby vignette',
    persona: 'Persona',
    telemetry: 'Telemetry',
    liveMode: 'Live',
    close: 'Close',
    inspect: name => `Inspect ${name} mascot`
  },
  gamification: {
    hudLabel: 'Swarm progression and gamification',
    displayLabel: 'Mascot & Gamification',
    levelShort: lvl => `Lv.${lvl}`,
    xpProgress: (cur, next) => `${cur} / ${next} XP`,
    streak: n => `${n} streak`,
    waveCompleteTitle: 'Wave Complete!',
    waveCompleteSub: (done, total, xp) => `${done}/${total} packets integrated · +${xp} XP earned`,
    phase: {
      launch: 'Launch',
      plan: 'Plan',
      build: 'Build',
      verify: 'Verify',
      shipped: 'Shipped'
    },
    badges: {
      first_wave: { label: 'First Wave', proof: 'Completed first swarm work packet' },
      cache_master: { label: 'Cache Whisperer', proof: 'Reached >= 80% prompt-cache hit rate' },
      yield_saver: { label: 'Token Alchemist', proof: 'Saved >= 25k tokens via compact yields' },
      clean_sweep: { label: 'Clean Sweep', proof: 'Completed run with zero failures and zero conflicts' },
      pyramid_commander: { label: 'Pyramid Commander', proof: 'Orchestrated a multi-tier Pyramid swarm (> 12 workers)' },
      streak_flame: { label: 'Hot Streak', proof: 'Reached a 5+ clean completion streak' },
      conflict_resolver: { label: 'Zero-Conflict Merge', proof: 'Landed Git Worktree run with zero conflicts' },
      resilient_recovery: { label: 'Breaker Survivor', proof: 'Preserved completed work across a provider halt' }
    }
  },
  cmd: {
    toggle: 'Toggle Hermes Swarm Cockpit',
    keywords: 'swarm cockpit workers topology route cache mascot gamification'
  },
  settings: {
    title: 'Hermes Swarm',
    subtitle: 'Zero-config multi-agent orchestration built on hermes_sdk.',
    ceilingNote: 'Concurrency ceiling M is inherited directly from Hermes delegation.max_concurrent_children (single source of truth).',
    displayTitle: 'Mascot & Gamification Display',
    displayDesc: 'Controls 64x64 crispEdges pixel-art mascots, WAAPI animations, delta pop-ups, XP progression, and achievement badges. Stored locally via plugin SDK ctx.storage.'
  }
}

const AR = {
  panel: {
    title: 'سرب هيرميس',
    emptyTitle: 'لا يوجد تشغيل سرب نشط',
    emptyBody: 'ابدأ سرباً بأمر /swarm في الدردشة لعرض التوازي وعزل المساحة والمسارات وكفاءة الكاش والشخصيات المتحركة ونقاط الخبرة هنا.',
    expand: 'توسيع لوحة السرب',
    collapse: 'طي لوحة السرب',
    openSidecar: 'فتح اللوحة الجانبية',
    pause: 'إيقاف مؤقت',
    resume: 'استئناف',
    resetBreaker: 'إعادة ضبط القاطع',
    stop: 'إيقاف',
    undo: 'تراجع',
    cancel: 'إلغاء',
    confirmStopTitle: 'إيقاف تشغيل السرب النشط؟',
    confirmStopDesc: 'يوقف المهام المتبقية مع الحفاظ على الحزم المكتملة والمخرجات المحفوظة.',
    confirmUndoTitle: 'التراجع عن تغييرات السرب المدمجة؟',
    confirmUndoDesc: 'يعيد مساحة العمل إلى حالتها السابقة باستخدام نسخة التراجع المحفوظة.',
    report: 'التقرير',
    historyShow: 'السجل والمخرجات',
    historyHide: 'إخفاء السجل والمخرجات',
    handover: 'التسليم',
    proofCapsule: 'كبسولة الإثبات',
    proof: 'إثبات',
    outboxTitle: n => `صندوق الإجراءات (${n} معلّق)`,
    approve: 'اعتماد',
    dismiss: 'رفض',
    approveAll: 'اعتماد الكل',
    dismissAll: 'رفض الكل',
    noPastRuns: 'لا توجد تشغيلات سابقة مسجلة بعد.',
    decidedOutbox: list => `إجراءات محسومة: ${list}`,
    artifactMissing: (kind, id) => `المخرج (${kind}) غير موجود للتشغيل ${id}`,
    errorBoundaryTitle: 'حدث خطأ غير متوقع في لوحة السرب',
    errorBoundaryRetry: 'إعادة المحاولة',
    controlError: 'فشل تنفيذ أمر التحكم.',
    workersHeading: 'العاملون',
    leadsHeading: 'قادة الهرم',
    leavesHeading: 'العاملون المنفذون',
    spotlightHint: (live, total) => `${live} متحرك · ${total - live} ثابت 60 FPS`,
    showMore: n => `عرض الكل (${n})`,
    showLess: 'عرض أقل'
  },
  scaling: {
    flat: 'مسطّح',
    pyramid: 'هرمي',
    elastic: 'مرن',
    workers: (active, cap) => (cap > 0 ? `${active} / ${cap} عامل` : `${active} نشط`),
    title: 'سقف التوازي موروث مباشرة من إعداد Hermes delegation.max_concurrent_children'
  },
  workspace: {
    gitWorktree: 'فرع Git معزول',
    nonGit: 'مجلد غير Git',
    remoteScoped: 'نطاق عن بُعد',
    healthy: 'سليم',
    scopeWarn: 'تحذير نطاق',
    conflicts: n => (n === 1 ? 'تعارض واحد' : `${n} تعارضات`)
  },
  route: {
    defaultLabel: 'الافتراضي',
    fallback: 'احتياطي',
    refused: 'مرفوض',
    saved: tok => `تم توفير ${tok}`
  },
  telemetry: {
    cacheHit: pct => `كاش ${pct}`,
    yieldSaved: tok => `توفير المخرجات ${tok} توكن`,
    steps: n => `${n} خطوات`,
    tokensSaved: tok => `تم توفير ${tok} توكن`
  },
  breaker: {
    billing: 'توقف بسبب الفوترة أو الرصيد (402)',
    rateLimit: 'انتظار بسبب حد المعدّل (429)',
    conflict: 'توقف بسبب تعارض دمج',
    generic: 'تم تفعيل قاطع الحماية',
    retryIn: s => `إعادة المحاولة خلال ${s}ث`
  },
  mascot: {
    state: {
      thinking: 'يفكّر',
      writing: 'يكتب',
      reading: 'يقرأ',
      searching: 'يبحث',
      running: 'ينفّذ',
      waiting_tool: 'ينتظر',
      coordinating: 'ينسّق',
      reviewing: 'يراجع',
      standby: 'استعداد',
      done: 'مكتمل',
      celebrating: 'يحتفل',
      blocked: 'محجوب'
    },
    reaction: {
      '402': 'توقف الرصيد 402',
      '429': 'انتظار 429',
      conflict: 'تعارض دمج',
      error: 'خطأ'
    },
    idle: {
      coffee: 'يشرب القهوة',
      phone: 'يتابع التحديثات',
      music: 'يستمع للموسيقى'
    },
    studioTitle: name => `استوديو الشخصية — ${name}`,
    previewStates: 'معاينة الحالات',
    idleVignette: 'حالة الاستعداد',
    persona: 'الشخصية',
    telemetry: 'القياسات',
    liveMode: 'مباشر',
    close: 'إغلاق',
    inspect: name => `فحص شخصية ${name}`
  },
  gamification: {
    hudLabel: 'تقدّم السرب ونظام المكافآت',
    displayLabel: 'الشخصيات والمكافآت',
    levelShort: lvl => `مستوى ${lvl}`,
    xpProgress: (cur, next) => `${cur} / ${next} XP`,
    streak: n => `سلسلة ${n}`,
    waveCompleteTitle: 'اكتملت الموجة!',
    waveCompleteSub: (done, total, xp) => `تم دمج ${done}/${total} حزمة · +${xp} XP`,
    phase: {
      launch: 'إطلاق',
      plan: 'تخطيط',
      build: 'بناء',
      verify: 'تحقق',
      shipped: 'مكتمل'
    },
    badges: {
      first_wave: { label: 'الموجة الأولى', proof: 'أكمل أول حزمة عمل في السرب' },
      cache_master: { label: 'خبير الكاش', proof: 'وصل إلى نسبة إصابة كاش 80% أو أكثر' },
      yield_saver: { label: 'موفّر التوكنات', proof: 'وفّر 25 ألف توكن أو أكثر عبر الملخصات المضغوطة' },
      clean_sweep: { label: 'اجتياز نظيف', proof: 'أكمل التشغيل بدون أخطاء أو تعارضات' },
      pyramid_commander: { label: 'قائد الهرم', proof: 'أدار سرباً هرمياً بأكثر من 12 عاملاً' },
      streak_flame: { label: 'سلسلة مشتعلة', proof: 'وصل إلى 5 إكمالات متتالية نظيفة' },
      conflict_resolver: { label: 'دمج بلا تعارض', proof: 'دمج تشغيل Git Worktree بدون أي تعارض' },
      resilient_recovery: { label: 'ناجي القاطع', proof: 'حافظ على العمل المكتمل رغم توقف المزوّد' }
    }
  },
  cmd: {
    toggle: 'إظهار أو إخفاء لوحة سرب هيرميس',
    keywords: 'سرب لوحة عمال هرم مسار كاش شخصية مكافآت'
  },
  settings: {
    title: 'سرب هيرميس',
    subtitle: 'تنسيق وكلاء متعددين بدون إعداد مسبق ومبني على hermes_sdk.',
    ceilingNote: 'سقف التوازي M موروث مباشرة من إعداد Hermes delegation.max_concurrent_children (مصدر واحد للحقيقة).',
    displayTitle: 'عرض الشخصيات والمكافآت',
    displayDesc: 'يتحكم في شخصيات 64x64 البكسلية، وحركات WAAPI، وإشعارات الفروقات، ونقاط الخبرة، والشارات. يُحفظ محلياً عبر ctx.storage.'
  }
}

const isRtlLocale = locale => String(locale || '').trim().toLowerCase().startsWith('ar')

const resolveHostLocale = explicitLocale => {
  const explicit = String(explicitLocale || '').trim().toLowerCase()
  if (explicit) return explicit
  if (typeof document !== 'undefined' && document.documentElement) {
    const lang = String(document.documentElement.lang || '').trim().toLowerCase()
    if (lang) return lang
    if (String(document.documentElement.dir || '').trim().toLowerCase() === 'rtl') return 'ar'
  }
  return 'en'
}

const useSwarmLocale = () => {
  const hostI18n = SdkNs && typeof SdkNs.useI18n === 'function' ? SdkNs.useI18n() : null
  const locale = resolveHostLocale(hostI18n && hostI18n.locale)
  const isRtl = isRtlLocale(locale)
  return { locale, isRtl, dir: isRtl ? 'rtl' : 'ltr' }
}

const lookupKey = (bundle, key) =>
  String(key || '')
    .split('.')
    .reduce((acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined), bundle)

const translateFromBundle = (bundle, key, ...args) => {
  const val = lookupKey(bundle, key)
  if (typeof val === 'function') return String(val(...args))
  if (typeof val === 'string') return val
  return ''
}

const fallbackTranslate = (key, ...args) =>
  translateFromBundle(EN, key, ...args) || String(key || '')

const useSwarmText = () => {
  const { locale } = useSwarmLocale()
  const localBundle = isRtlLocale(locale) ? AR : EN
  const sdkT = SdkNs && typeof SdkNs.usePluginI18n === 'function' ? SdkNs.usePluginI18n(ID) : null
  return useCallback(
    (key, ...args) => {
      if (typeof sdkT === 'function') {
        try {
          const out = sdkT(key, ...args)
          if (out && out !== key) return out
        } catch {
          /* fall back to built-in locale bundle */
        }
      }
      return translateFromBundle(localBundle, key, ...args) || fallbackTranslate(key, ...args)
    },
    [localBundle, sdkT]
  )
}
