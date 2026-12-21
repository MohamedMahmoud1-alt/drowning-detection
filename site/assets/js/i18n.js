/* NAJA — language layer.
   English lives in the markup; Arabic lives here, written as Arabic, not as a
   translation of the English. Dynamic strings (charts, console) are in S. */
window.NAJA = window.NAJA || {};
(function (N) {
  'use strict';

  N.ar = {
    'page.title': 'نجاة — رؤية حاسوبية للمسابح',
    'nav.problem': 'المشكلة',
    'nav.system': 'النظام',
    'nav.results': 'القياسات',
    'nav.limits': 'الحدود',
    'nav.chain': 'سلسلة الحادث',
    'nav.open': 'لوحة التشغيل',

    'hero.eyebrow': 'مشروع تخرج · رؤية حاسوبية · 2026',
    'hero.title': 'كاميرا المسبح التي تُحصي الثواني.',
    'hero.lede': 'يتابع «نجاة» كل سابح داخل الكادر، ويحسب كم مضى له تحت الماء، ويحوّل ذلك إلى أحداث متدرجة: عدّاد غوص، ودرجة خطورة، وحادث له مسؤول وزمن استجابة.',
    'hero.cta1': 'افتح لوحة التشغيل',
    'hero.cta2': 'اقرأ تقرير المشروع',
    'hero.chip': 'نموذج بحثي',
    'hero.status': 'غير منشور، ولم يُختبر في مسبح حقيقي، وغير معتمد للاستخدام في السلامة. دقة الإنذارات واستدعاؤها لم تُقَس قط، وعلى المقطع الوحيد الذي شُغّل عليه النظام لم يصدر أي إنذار بأي درجة.',

    'frame.cam': 'كاميرا المسبح 01 · 1280×720 · 30 إطار/ث',
    'frame.frame': 'الإطار 240 / 524',
    'frame.k1': 'زمن المقطع',
    'frame.k2': 'مُتابَعون',
    'frame.k3': 'تحت السطح',
    'frame.cap': 'مخرجات مسجّلة من مقطع القياس، وليست بثًّا مباشرًا. المربعات ودرجات الخطورة وعلامات الغوص يرسمها النظام نفسه، والأرقام أعلاه من قياساته إطارًا بإطار عند هذا الإطار.',
    'frame.alt': 'مخرجات النظام المسجّلة: مربعات حول السابحين مع درجات الخطورة، وعلامات على من هم تحت السطح',

    'm.fps': 'متوسط الإطارات في الثانية من الطرف إلى الطرف، على Tesla T4 واحدة',
    'm.lat': 'متوسط زمن الإطار؛ والشريحة 95 عند 20.94 مللي ثانية من ميزانية 33.3',
    'm.alarms': 'إنذارات بأي درجة على المقطع الوحيد الذي جرى قياسه',

    'r.raw': 'مخططات Ultralytics الأصلية، منسوخة من results/figures ولمن يريد الملفات كما هي: <a href="assets/BoxPR_curve.png">BoxPR_curve.png</a> · <a href="assets/confusion_matrix.png">confusion_matrix.png</a> · <a href="assets/realtime_benchmark_test_pool.png">realtime_benchmark_test_pool.png</a>',

    'p.eyebrow': 'المشكلة',
    'p.statement': 'الغريق لا يُحدث صوتًا. الكاميرا تسجّل، ولا أحد يحسب الثواني.',
    'p.p1': 'الإشراف على المسبح إنسان ينظر إلى شاشات كثيرة. الانتباه محدود ومتقطع: نصف الدقيقة التي تُصرف في الطرف الضحل هي نصف دقيقة لا تُصرف في العميق. والحالة الخطرة ليست الصاخبة، بل سابح يغيب عند الحافة البعيدة ويبقى هناك.',
    'p.p2': 'مصنّف الإطارات يجيب عن سؤال واحد: هل يبدو هذا المربع الآن كشخص يغرق؟ ولمن هو تحت السطح بالفعل، الإجابة الصادقة غالبًا أن لا مربع أصلًا.',
    'p.p3': 'المعلومة الحقيقية في الزمن: كم مضى لهذا الشخص بعيدًا عن العين، وهل ينكمش مربعه، وهل ينجرف إلى الأسفل، وهل هبطت ثقته قبل أن يختفي. هذه مسألة تتبّع لها ساعة، لا مسألة تصنيف، وهي ما بُني عليه النظام.',

    's.eyebrow': 'النظام',
    's.title': 'أربع مراحل، وحساب واحد لكل سابح.',
    's.sub': 'ثلاث مراحل تعمل اليوم. الرابعة مكتوبة ولم تُدرَّب قط، فلا تساهم في أي رقم في هذه الصفحة.',
    's.s1t': 'الاكتشاف',
    's.s1d': 'YOLO26n بصنفين، سباحة وغرق. عتبة الثقة 0.18 مقصودة: الطبقة الزمنية هي التي تُرشّح، وفقدان سابح أخطر من مربع خاطئ.',
    's.s2t': 'التتبّع',
    's.s2d': 'ByteTrack بذاكرة 120 إطارًا، ثم هويات موحّدة تُعيد التعرّف على السابح بعد غطسة أو احتجاب أو ظهور رأس وكتفين.',
    's.s3t': 'الاستدلال الزمني',
    's.s3d': 'آلة حالات لكل سابح: عدّادات الغوص، وإشارات الهبوط، وتلاشي الثقة، ودرجة خطورة مدمجة من 0 إلى 1 تُحرّك أحداثًا متدرجة.',
    's.s4t': 'قراءة الحركة',
    's.s4d': 'نموذج VideoMAE يقيّم 2.4 ثانية من حركة كل سابح ويدمج احتماله في درجة الخطورة. لا يوجد ملف أوزان، فلم يُنتج درجة حقيقية يومًا.',
    's.s4p': 'موصول · بلا أوزان',

    't.h1': 'المعامل',
    't.h2': 'القيمة في الشيفرة',
    't.h3': 'مصدرها',
    't.r1': 'عتبة ثقة الاكتشاف',
    't.r2': 'دخل الكاشف',
    't.r3': 'المتتبّع',
    't.r4': 'إعادة التعرّف',
    't.r5': 'عدّادات الغوص',
    't.r6': 'ضيق السطح',
    't.r7': 'نافذة التصعيد',
    't.r8': 'حِزم الاختبارات',

    'r.eyebrow': 'القياسات',
    'r.title': 'ماذا تقول الأرقام فعلًا.',
    'r.sub': 'كل رقم في هذه الصفحة مأخوذ من ملف داخل المستودع، وكل رقم يذكر ملفه. وحيث لا يوجد رقم، تقول الصفحة ذلك بدل أن تملأه.',

    'c1.t': 'جودة الكاشف على مدى عشر دورات تدريب',
    'c1.u': 'mAP@50 · مجموعة التحقق',
    'c1.s': 'أفضل دورة هي الخامسة (0.349)، والعاشرة 0.348. عشر دورات لا تُثبت أن النموذج استقر، بل أن الجدول الزمني انتهى.',
    'c1.cap': 'الدقة والاستدعاء وmAP لكل دورة، كما كتبتها Ultralytics بعد كل دورة. المنحنى يستوي عند الدورة الخامسة ولا يتحسّن بعدها.',

    'c2.t': 'لكل صنف، عند عتبة 0.25',
    'c2.u': 'بالمئة',
    'c2.s': 'الدقة والاستدعاء لكل صنف عند عتبة 0.25، من مصفوفة الالتباس نفسها.',
    'c2.cap': 'محسوبة من أعداد مصفوفة الالتباس المنشورة (الصفوف توقّعات، والأعمدة الحقيقة) في مرور التحقق.',

    'c3.t': 'زمن الإطار على مدى 524 إطارًا',
    'c3.u': 'إطارات في كل مدى',
    'c3.s': 'إطارَان تجاوزا ميزانية 33.3 مللي ثانية للـ30 إطارًا في الثانية، وكلاهما في البداية. الإطار الأول (424 مللي ثانية) تسخين للنواة وهو في المدى الأخير.',
    'c3.cap': 'زمن الإطار من الطرف إلى الطرف داخل حلقة المعالجة: الاكتشاف والتتبّع والمحرك الزمني والرسم. فك ترميز الفيديو غير محسوب.',

    'c4.t': 'نموذج ينجح على UDDD ولا ينتقل',
    'c4.u': 'mAP@50 · إجمالي',
    'c4.s': 'بعد ضبطه من أوزان الغرق يبلغ النموذج 0.766 على التقسيم المثبَّت في ديسمبر، حيث يبدأ الاختبار بإطار واحد بعد آخر إطار تدريب، و0.812 على صنف الغرق فيه. وبعد إعادة بناء التقسيم بإسقاط النطاق الفاصل، ليبدأ الاختبار بعد 432 إطارًا من التدريب، يبلغ النموذج نفسه 0.117 لصنف الغرق باستدعاء 0.000. وعلى تصوير المشروع يسجل 0.006، و0.000 حين يُعاد بناء الطرفين كمقاطع 224 بكسل متطابقة.',
    'c5.t': 'النموذج نفسه، على تقسيم بفاصل حقيقي',
    'c5.u': 'الغرق · اختبار محجوز',
    'c5.s': 'أُعيد بناء التقسيم بإسقاط النطاق الفاصل: 3,927 للتدريب و497 للتحقق و493 للاختبار، وأول إطار اختبار يبعد 432 إطارًا (14.4 ثانية) عن آخر إطار تدريب. يهبط mAP@50 لصنف الغرق من 0.766 إلى 0.117، والاستدعاء إلى 0.000، بينما تصمد السباحة عند 0.746 والاضطراب عند 0.9999. وبالفحص إطارًا بإطار عند عتبة 0.001 لا يظهر أي مربع غرق على أي من إطارات الاختبار الـ493، بل يسمّي النموذج الغريق «سابحًا» بثقة 0.92-0.93، ويجد السباحة في 231 إطارًا من 231 بمتوسط ثقة 0.90.',
    'c5.cap': 'التحقق لم يكن يستطيع كشف ذلك: فهو ما زال بين كتلتَي تدريب، ولذلك يقرأ mAP@50 للغرق على التحقق 1.000 عند كل نقطة حفظ في كل تشغيل.',
    'c4.cap': 'الضابط المرجعي وراء العمود الأوسط: تثبيت المعمار وتغيير أوزان البداية وحده حرّك mAP@50 لصنف الغرق بمقدار +0.267، ونموذج أكبر أربع مرات من البداية نفسها حرّكه بـ+0.010.',

    'vid.cap': 'مخرجات النظام نفسه على مقطع القياس، مسجّلة لا مباشرة: مربع ودرجة خطورة لكل سابح، وقراءة لحظية للإطارات والزمن، وعلامات برتقالية بعدّادات لمن هم تحت السطح. وهذا المقطع هو التصوير الوحيد الذي شُغّل عليه النظام.',
    'k1.h': 'أقرب مسافة إلى إنذار',
    'k1.p': 'أطول غوص 4.2 ثانية مقابل عدّاد إنذار عند 5.0. وأعلى احتمال غرق مُنعَّم 0.314 مقابل خط الخطر 0.35. أنهى التشغيل مسافته على 0.8 ثانية و0.04 احتمال من أول إنذار.',
    'k2.h': 'هويات لا شظايا',
    'k2.p': '76 هوية خام من ByteTrack صارت 37 سابحًا، مع رفض 8 مسارات كضوضاء، على المقطع نفسه. بدون تلك الطبقة، كل انقسام يبدو شخصًا جديدًا يظهر وآخر يختفي.',
    'k3.h': 'ماذا أنتج المقطع',
    'k3.p': '54 حدثًا: 11 بداية غوص، و29 خروجًا من الحدود، و14 عودة إلى السطح، وصفر إنذارات أو حالات حرجة. المقطع يختبر التتبّع وانتقالات الحالة، لا مسار الإنذار.',

    'l.eyebrow': 'الحدود المعروفة',
    'l.title': 'ما ليس هذا.',
    'l.sub': 'ليست تحفّظات في أسفل صفحة. هي السبب في أن بقية الأرقام موثوقة.',
    'l1.fig': 'غير مقيسة',
    'l1.t': 'دقة الإنذارات واستدعاؤها',
    'l1.p': 'لا توجد حقيقة أرضية مؤشَّرة للأحداث، فلا شيء هنا يُثبت كم مرة سينذر النظام. كل قياس في المشروع مقياس كشف أو تصنيف مقطع أو زمن تشغيل. أما ما يُثبته التقسيم المحجوز فهو أن كشف الغرق لا يعمّم: انظر نتيجة الانتقال أعلاه.',
    'l2.t': 'الانتقال ينهار',
    'l2.p': 'النموذج المدرَّب على الغرق يسجل 0.766 على التقسيم المثبَّت في ديسمبر، حيث يبدأ الاختبار بإطار واحد بعد آخر إطار تدريب، و0.812 على صنف الغرق فيه. وبعد إعادة بنائه بإسقاط النطاق الفاصل، ليبدأ الاختبار بعد 432 إطارًا من التدريب، يبلغ النموذج نفسه 0.117 لصنف الغرق باستدعاء 0.000. وعلى تصوير المشروع يسجل 0.006، و0.000 حين يتطابق الطرفان كمقاطع.',
    'l3.fig': '1 من 32',
    'l3.t': 'التأشير على مستوى المقطع',
    'l3.p': 'تسمية الغرق تُختم على معظم إطارات مقطع يحتوي غرقًا، لا على لحظته. ومن 32 حدثًا مشتقًا جرى أخذ عينة منها، واحد قابل سابحًا يغيب فعلًا، و24 لم يقابل، و7 غير واضحة.',
    'l4.fig': '0.117',
    'l4.t': 'محجوز، والغرق لا يصمد',
    'l4.p': 'أقصى ما يوجد من دليل غرق لم يره النموذج هو 131 إطارًا، أي 4.4 ثانية، من لقطة واحدة تبدأ بعد 432 إطارًا من آخر إطار تدريب. عند عتبة 0.001 لا يظهر أي مربع غرق على أي من إطارات الاختبار الـ493، وعند 0.00005 على عيّنة منها لا يظهر أيضًا: النموذج يسمّي الغريق «سابحًا» بثقة 0.92-0.93. ويجد السباحة في 231 إطارًا من 231 بمتوسط ثقة 0.90، فالفشل في التصنيف لا في الكشف. ولا يوجد مسبح ثانٍ ولا كاميرا ثانية ولا ترخيص للتصوير.',
    'l5.fig': 'لم تعمل قط',
    'l5.t': 'سلسلة الحادث لم تُنفَّذ',
    'l5.p': 'لا n8n حي، ولا ضغطة تيليجرام حقيقية، ولا جدول جوجل، ولا بريد، ولا نداء Gemini؛ وPostgres كائن بايثون في الاختبارات. وSQL التي تحمل كل ضمانة لم تُنفَّذ على خادم.',
    'l6.fig': 'بلا تدريب',
    'l6.t': 'طبقة السلوك',
    'l6.p': 'المرحلة الرابعة موصولة وبلا ملف أوزان، في المستودع أو خارجه. وهي الطبقة الوحيدة التي قد تلتقط سابحًا ظاهرًا لكن سلوكه خطأ، واليوم لا تضيف شيئًا.',

    'ch.eyebrow': 'سلسلة الحادث',
    'ch.title': 'من إطار إلى استجابة، وعلى ساعة.',
    'ch.sub': 'النظام يُصدر أحداثًا، وn8n يمنحها حالة: من أُبلغ، ومتى، وماذا حدث بعدها.',
    'ch1.t': 'التسليم',
    'ch1.p': 'حِمل واحد لكل حدث، يُرسل خارج خيط الفيديو: معرّف الحادث، والسابح، والمربع، ومنطقة المسبح، وإطار مقصوص، ورمز إقرار موقَّع. والإنذار والتصعيد الذي يليه يشتركان في حادث واحد، فلا تُصفَّر ساعة التصعيد.',
    'ch2.t': 'التسجيل',
    'ch2.p': 'Postgres هو السجل والمرجع، وجدول جوجل صورة منه: إن تباطأ جوجل وصل الصف متأخرًا، وإن فشلت الكتابة بقي علم يُصلحه إعادة المحاولة.',
    'ch3.t': 'التنبيه',
    'ch3.p': 'يصل إلى المنقذ الإطارُ ومعرّف السابح ومنطقة المسبح وزر مضمّن يحمل الرمز الموقَّع. والزر وحده هو ما يستطيع الإقرار.',
    'ch4.t': 'التصعيد',
    'ch4.p': 'إن لم يُقرّ أحد داخل النافذة ولم يعد السابح إلى السطح، يصل الحادث إلى مشرف الغرفة وبريده. جملة SQL واحدة تقرّر من يُنادى، فلا يستطيع المؤقّت والمراقب أن يفعلاها معًا.',
    'ch5.t': 'الإغلاق',
    'ch5.p': 'الضغطة تسجّل زمن الاستجابة، ويكتب Gemini ملخصًا، ويُغلق الصف، ويُرسل التقرير بالبريد. والضغطة بعد التصعيد تُحفظ كـCLOSED_LATE_ACK بالطوابع الزمنية كلها ودون نداء ثانٍ.',
    'ch6.t': 'التلخيص',
    'ch6.p': 'عند نهاية التشغيل يُرسل ملخص واحد للأحداث المهمة بالبريد. هذه السلسلة كلها، ولا شيء فيها يقرّر إن كان الإنذار صحيحًا.',
    'ch.p1h': 'مُثبت بالاختبارات',
    'ch.p1a': 'التصعيد يقع عند 8.000 ثانية لا عند 7.999.',
    'ch.p1b': 'المؤقّت والمراقب ينادِيان مرة واحدة بينهما.',
    'ch.p1c': 'روابط الإقرار المزوّرة والمعادة والمنتهية تُرفض، وكذلك الإقرار من محادثة أخرى.',
    'ch.p1d': 'انقطاع Gemini لا يمنع إغلاق الحادث، وامتلاء الطابور يُنادي بدل أن يُسقط.',
    'ch.p2h': 'لم تُنفَّذ قط',
    'ch.p2a': 'لا نسخة n8n حية استوردت سير العمل.',
    'ch.p2b': 'لا بوت تيليجرام حقيقي أرسل تنبيهًا أو تلقّى ضغطة.',
    'ch.p2c': 'لا Postgres ولا جدول ولا بريد ولا نداء Gemini؛ وواتساب لم يعمل قط.',
    'ch.p2d': 'لم تُقتل عملية في منتصف النافذة لاختبار المراقب.',

    'a.eyebrow': 'لمن هذا',
    'a.title': 'أداة بحث، لا حارس.',
    'a1.t': 'مشغّلو المسابح',
    'a1.p': 'لرؤية ما تستطيع الكاميرا قوله وما لا تستطيع عن مسبح، قبل إنفاق مال على شيء يدّعي أنه يستطيع.',
    'a2.t': 'مشرفو الإنقاذ',
    'a2.p': 'دراسة لزمن الاستجابة والتصعيد: من يُبلَّغ، وبأي سرعة، وماذا يحدث إن لم يضغط أحد الزر.',
    'a3.t': 'فرق البحث',
    'a3.p': 'مثال عملي على القياس الأمين: تقسيمات بلا تسريب، وضابط مرجعي متكافئ القدرة، والنتيجة السلبية منشورة بجوار الإيجابية.',
    'a.not': 'ليس للإشراف دون إنسان، ولا للاعتماد، ولا بديلًا عن المنقذ. لا ينبغي أن يراقب أحد مسبحًا عبر هذا النظام.',

    'cta.t': 'افتح لوحة التشغيل.',
    'cta.p': 'إعادة عرض لتشغيل القياس المسجّل، ومنظر تخطيطي للمسبح، وتدريب تصعيد موسَّم. بيانات عيّنة في كل مكان، بلا خدمة حية وبلا إنذارات حقيقية.',
    'cta.b': 'ادخل لوحة التشغيل',

    'f.inst': 'كلية الهندسة · جامعة الإسماعيلية الجديدة الأهلية',
    'f.about': 'مشروع تخرج من جامعة الإسماعيلية الجديدة الأهلية: خط معالجة رؤية حاسوبية لتصوير المسابح، وحساب أمين لما يقيسه.',
    'f.team': 'الفريق',
    'f.docs': 'المستندات',
    'f.report': 'تقرير المشروع',
    'f.eval': 'التقييم',
    'f.chain': 'مراجعة سلسلة الحادث',
    'f.note': 'نموذج بحثي. تصوير التدريب طرف ثالث وترخيصه غير محسوم، فقد لا يكون المقطع في هذه الصفحة قابلًا لإعادة النشر.'
  };

  /* Dynamic strings: charts, console. */
  N.S = {
    en: {
      'chart.epoch': 'epoch',
      'chart.map50': 'mAP@50',
      'chart.pct': '%',
      'chart.precision': 'precision',
      'chart.recall': 'recall',
      'chart.drown': 'drown',
      'chart.swim': 'swim',
      'chart.best': 'best epoch',
      'chart.latency': 'latency (ms)',
      'chart.frames': 'frames',
      'chart.budget': '30 fps budget 33.3 ms',
      'chart.over': 'over budget',
      'chart.uddd': 'UDDD test split',
      'chart.full': 'project frames',
      'chart.crop': 'project crops',
      'chart.map': 'mAP@50',
      'chart.arms': 'other arms'
    },
    ar: {
      'chart.epoch': 'الدورة',
      'chart.map50': 'mAP@50',
      'chart.pct': '%',
      'chart.precision': 'الدقة',
      'chart.recall': 'الاستدعاء',
      'chart.drown': 'غرق',
      'chart.swim': 'سباحة',
      'chart.best': 'أفضل دورة',
      'chart.latency': 'الزمن (مللي ثانية)',
      'chart.frames': 'إطارات',
      'chart.budget': 'ميزانية 30 إطارًا/ث: 33.3 مللي ثانية',
      'chart.over': 'فوق الميزانية',
      'chart.uddd': 'مجموعة اختبار UDDD',
      'chart.full': 'إطارات المشروع',
      'chart.crop': 'مقاطع المشروع',
      'chart.map': 'mAP@50',
      'chart.arms': 'أذرع أخرى'
    }
  };

  N.lang = 'en';
  N.listeners = [];

  N.t = function (key) {
    var table = N.S[N.lang] || N.S.en;
    if (table[key] != null) return table[key];
    if (N.lang === 'ar' && N.ar[key] != null) return N.ar[key];
    return N.S.en[key] != null ? N.S.en[key] : key;
  };

  N.original = new Map();

  N.applyStatic = function () {
    var lang = N.lang;
    document.querySelectorAll('[data-ar-key]').forEach(function (el) {
      var key = el.getAttribute('data-ar-key');
      if (!N.original.has(el)) N.original.set(el, el.innerHTML);
      if (lang === 'ar' && N.ar[key] != null) {
        el.innerHTML = N.ar[key];
        el.setAttribute('lang', 'ar');
      } else {
        el.innerHTML = N.original.get(el);
        el.removeAttribute('lang');
      }
    });
    document.querySelectorAll('[data-ar-alt]').forEach(function (el) {
      if (!N.original.has(el)) N.original.set(el, el.getAttribute('alt') || '');
      var key = el.getAttribute('data-ar-alt');
      el.setAttribute('alt', lang === 'ar' && N.ar[key] ? N.ar[key] : N.original.get(el));
    });
    if (!N.origTitle) N.origTitle = document.title;
    var titleKey = document.documentElement.getAttribute('data-title-key');
    if (titleKey && lang === 'ar' && N.ar[titleKey]) document.title = N.ar[titleKey];
    else document.title = N.origTitle;
  };

  N.setLang = function (lang, opts) {
    N.lang = (lang === 'ar') ? 'ar' : 'en';
    document.documentElement.setAttribute('lang', N.lang);
    document.documentElement.setAttribute('dir', N.lang === 'ar' ? 'rtl' : 'ltr');
    document.querySelectorAll('[data-lang-btn]').forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-lang-btn') === N.lang ? 'true' : 'false');
    });
    try { localStorage.setItem('naja-lang', N.lang); } catch (e) {}
    N.applyStatic();
    if (!opts || opts.notify !== false) {
      N.listeners.forEach(function (fn) { try { fn(N.lang); } catch (e) {} });
    }
  };

  N.onChange = function (fn) { N.listeners.push(fn); };
})(window.NAJA);

/* ---------------- console: Arabic ---------------- */
(function (N) {
  'use strict';
  Object.assign(N.ar, {
    'app.page.title': 'لوحة نجاة — تشغيل مسجّل',
    'app.group': 'الكونسول',
    'app.nav.det': 'الاكتشاف',
    'app.nav.pool': 'منظر المسبح',
    'app.nav.inc': 'الحوادث',
    'app.nav.chain': 'التصعيد',
    'app.nav.model': 'الكاشف',
    'app.inst': 'جامعة الإسماعيلية الجديدة الأهلية<br>كلية الهندسة',
    'app.side.t': 'محاكاة فقط',
    'app.side.d': 'بيانات مسجّلة وعيّنات. لا كاميرا ولا منقذ ولا رسالة: لا شيء هنا يصل إلى شخص حقيقي.',
    'app.back': 'عودة إلى الغلاف',
    'app.crumb': 'الكونسول',
    'app.sim': 'محاكاة · لا خدمة حية',
    'app.cover': 'الغلاف',

    'app.det.h': 'الاكتشاف',
    'app.det.sub': 'ثلاثة مداخل إلى الشاشة نفسها: التشغيل المسجّل، أو مقطع من عندك، أو كاميرا الجهاز. التشغيل المسجّل وحده خلفه مخرجات النموذج.',
    'app.det.chip': '524 إطارًا · 17.4 ثانية · شريحة T4 واحدة',
    'app.det.cam': 'كاميرا المسبح 01 — مسجّل',
    'app.det.rec': 'إعادة عرض',
    'app.det.alt': 'مخرجات النظام المسجّلة وفيها مربعات السابحين وعلامات الغوص',
    'app.det.tag': 'إعادة عرض · ليست مباشرة',
    'app.det.ticks': '54 حدثًا · 11 غوصة · 0 إنذار',
    'app.det.play': 'تشغيل',
    'app.det.pause': 'إيقاف',
    'app.det.cap': 'المربعات والدرجات وعلامات الغوص في الصورة يرسمها النظام نفسه. واللقطة عشر ثوانٍ من هذا التشغيل تُعرض على التكرار، أما الخط الزمني والأرقام فتغطي الـ17.4 ثانية كاملة. والخط الزمني يعلّم الأحداث الـ54 التي أصدرها.',
    'app.mode.replay': 'التشغيل المسجّل',
    'app.mode.clip': 'مقطعك',
    'app.mode.cam': 'كاميرا الجهاز',
    'app.mode.here': 'داخل هذه الصفحة',
    'app.mode.no': 'وخارجها: التتبّع وعدّادات الغوص والأحداث والإنذارات.',
    'app.mode.where': 'خط المعالجة الذي يفعل ذلك موجود في المستودع ويعمل على كرت رسوميات، والتشغيل المسجّل في التبويب الأول هو مخرجاته الحقيقية.',

    'app.det.toggle': 'شغّل الكاشف',
    'app.det.honest': 'كاشف المشروع نفسه (YOLO26n)، صُدِّر إلى ONNX ويعمل في هذه النافذة على معالج جهازك. الأوزان نفسها التي أنتجت التشغيل المسجّل. المصدر: docs/EVALUATION.md.',
    'app.det.gap': 'التشغيل المسجّل: 19.69 مللي ثانية للإطار على شريحة T4، أي 53.2 إطارًا في الثانية. وهنا: معالج جهازك عبر WebAssembly، بالمعدل الظاهر في القراءة أعلاه.',
    'app.det.gap.gpu': 'التشغيل المسجّل: 19.69 مللي ثانية للإطار على شريحة T4 بـ PyTorch، أي 53.2 إطارًا في الثانية. وهنا: الأوزان نفسها عبر WebGPU على كرت رسوميات جهازك، بالمعدل الظاهر أعلاه. عتاد مختلف وتشغيل مختلف، وليس القياس نفسه.',
    'app.det.honest.gpu': 'كاشف المشروع نفسه (YOLO26n) بصيغة ONNX، يعمل في هذه النافذة على كرت رسوميات جهازك عبر WebGPU. الأوزان ذاتها التي أنتجت التشغيل المسجّل. المصدر: docs/EVALUATION.md.',
    'app.det.be.auto': 'تلقائي',
    'app.det.be.cpu': 'المعالج',
    'app.det.be.gpu': 'الرسوميات',
    'app.det.st.nogpu': 'WebGPU غير متاح في هذا المتصفح، لذا يبقى الكاشف متوقفًا. اختر «المعالج» أو «تلقائي» ليعمل على المعالج.',
    'app.det.st.gpufail': 'لم يُكمل WebGPU إطارًا واحدًا على هذا الجهاز، لذا توقف الكاشف. اختر «المعالج» أو «تلقائي».',
    'app.det.st.gpufellback': 'لم يُكمل WebGPU إطارًا على هذا الجهاز، فانتقل الكاشف إلى المعالج تلقائيًا.',
    'app.det.st.loading': 'يُحمَّل النموذج، نحو 32 ميجابايت، مرة واحدة. على اتصال بطيء قد يستغرق وقتًا.',
    'app.det.st.loading2': 'ما زال النموذج يُحمَّل: ملف بحجم 32 ميجابايت والصفحة تنتظره، ولا شيء معطّل.',
    'app.det.st.err': 'تعذّر تحميل النموذج. المشغّل يعمل كما هو.',
    'app.det.st.nowasm': 'هذا المتصفح لا يشغّل WebAssembly، فالكاشف غير متاح. المشغّل يعمل كما هو.',
    'app.det.st.noclip': 'حمّل مقطعًا أولًا.',
    'app.det.st.nocam': 'شغّل الكاميرا أولًا.',
    'app.det.st.slow': 'هذا الجهاز بطيء على النموذج: أقل من إطارين في الثانية. المربعات تتحدّث بأقصى ما يستطيعه.',
    'app.det.st.run': 'توقّف الكاشف: فشل عند إطار.',
    'app.det.boxes': 'صناديق',
    'app.det.state.swim': 'سباحة',
    'app.det.state.drown': 'غرق؟',

    'app.clip.chip.on': 'فيديوك · الكاشف يعمل هنا',
    'app.clip.note.on': 'كاشف المشروع يعمل في هذه النافذة على جهازك. الإطارات لا تغادر المتصفح، ولا شيء يُرفع أو يُحفظ أو يُرسَل. وما يرسمه هو رأي الكاشف الخام إطارًا بإطار: بلا تتبّع، وبلا عدّادات غوص، وبلا إنذارات.',
    'app.cam.chip.on': 'كاميرا المتصفح · الكاشف يعمل هنا',
    'app.cam.note.on': 'كاشف المشروع يعمل على بثّ الكاميرا داخل هذه النافذة. لا شيء يُرفع أو يُحفظ أو يُرسَل، ولا منقذ يراقب هذه الشاشة. وما تراه رأي الكاشف الخام، بلا تتبّع ولا عدّادات.',

    'app.clip.h': 'مقطع من عندك',
    'app.clip.chip': 'فيديوك · لا نموذج يعمل',
    'app.clip.tag': 'فيديوك · بلا تحليل',
    'app.clip.drop': 'أفلت مقطع فيديو هنا',
    'app.clip.pick': 'اختر ملفًا',
    'app.clip.hint': 'MP4 أو WebM أو MOV. يفتحه المتصفح في هذه النافذة، ولا يُرفع إلى أي مكان.',
    'app.clip.clear': 'إزالة الملف',
    'app.clip.foot': 'لا شيء على هذه الشاشة يُقاس أو يُوقَّت أو يُسجَّل.',
    'app.clip.note': 'الكاشف متوقّف. شغّله ليعمل نموذج المشروع نفسه على مقطعك داخل هذه النافذة: الأوزان ذاتها التي أنتجت التشغيل المسجّل، ولا شيء يغادر المتصفح. وما دام متوقّفًا ترى مقطعك كما هو: بلا مربعات، وبلا عدّادات، وبلا أحداث.',
    'app.clip.yes1': 'ملفك يُشغَّل في هذه النافذة من قرصك.',
    'app.clip.yes2': 'تشغيل وإيقاف وتحريك، بأدوات المتصفح نفسها.',
    'app.clip.yes3': 'لا رفع ولا تخزين ولا إرسال.',
    'app.clip.none': 'لم يُحمَّل أي ملف بعد.',
    'app.clip.errtype': 'هذا الملف ليس فيديو يستطيع المتصفح تشغيله. جرّب MP4 أو WebM أو MOV.',
    'app.clip.errplay': 'تعذّر على المتصفح فتح هذا الملف.',

    'app.cam.h': 'كاميرا الجهاز',
    'app.cam.chip': 'كاميرا المتصفح · بلا تحليل',
    'app.cam.tag': 'كاميرا المتصفح · ليست خط المعالجة',
    'app.cam.idle': 'الكاميرا مغلقة.',
    'app.cam.start': 'تشغيل الكاميرا',
    'app.cam.stop': 'إيقاف الكاميرا',
    'app.cam.perm': 'سيطلب المتصفح الإذن. لا تسجيل ولا تحليل ولا إرسال.',
    'app.cam.foot': 'الخروج من هذه النافذة يغلق الكاميرا.',
    'app.cam.note': 'هذا بثّ كاميرا المتصفح كما يخرج من الجهاز، والكاشف متوقّف. لا شيء يُحلَّل أو يُحفظ أو يُرسَل، ولا منقذ يراقب هذه الشاشة.',
    'app.cam.yes1': 'بثّ كاميرا المتصفح نفسه، بإذنه.',
    'app.cam.yes2': 'زر واحد يفتحها، وزر يغلقها ويحرّر الكاميرا.',
    'app.cam.yes3': 'لا رفع ولا تخزين ولا إرسال.',
    'app.cam.on': 'الكاميرا تعمل. لا تحليل.',
    'app.cam.stopped': 'أُوقفت الكاميرا.',
    'app.cam.starting': 'جارٍ طلب إذن الكاميرا…',
    'app.cam.denied': 'رُفض إذن الكاميرا. اسمح به من أيقونة الكاميرا في شريط العنوان، ثم أعد المحاولة.',
    'app.cam.nocam': 'لا توجد كاميرا على هذا الجهاز.',
    'app.cam.busy': 'الكاميرا مشغولة بتطبيق آخر. أغلقه ثم أعد المحاولة.',
    'app.cam.insecure': 'المتصفح لا يسمح بالكاميرا إلا عبر https أو localhost. افتح الموقع المنشور.',
    'app.cam.other': 'تعذّر فتح الكاميرا.',
    'app.kpi.active': 'سابحون متابعون',
    'app.kpi.active.d': 'داخل الكادر في هذه اللحظة',
    'app.kpi.sub': 'تحت السطح',
    'app.kpi.sub.d': 'غائصون في هذه اللحظة',
    'app.kpi.lat': 'زمن الإطار',
    'app.kpi.lat.d': 'من الطرف إلى الطرف، هذا الإطار',
    'app.kpi.fps': 'المعدل اللحظي',
    'app.kpi.fps.d': 'لحظي، هذا الإطار',
    'app.spark.t': 'زمن الإطار على مدى التشغيل',
    'app.spark.u': 'مللي ثانية',
    'app.spark.cap': 'المتوسط 19.69 مللي ثانية · الشريحة 95 عند 20.94 · الميزانية 33.3',
    'app.det.note': 'في هذا التشغيل لم يصدر أي إنذار بأي درجة. وأقرب حالة كانت غوصة 4.2 ثانية مقابل عدّاد إنذار عند 5.0.',

    'app.stream.h': 'مجرى الأحداث',
    'app.stream.chip': '0 إنذار',
    'app.stream.empty': 'اضغط تشغيل، أو اسحب الخط الزمني، لتقرأ الأحداث كما أصدرها التشغيل.',

    'app.pool.h': 'منظر المسبح',
    'app.pool.sub': 'تخطيط للممرات الستة. المواضع توضيحية، وكل حالة وعدّاد ودرجة من ملخص التشغيل لكل سابح.',
    'app.pool.chip': 'تخطيطي',
    'app.pool.panel': 'الممرات 1–6 · 12 من 37 سابحًا',
    'app.pool.foot': 'المواضع موضوعة للوضوح لا من الإطار. اختر أحدها لتقرأ أرقامه المسجّلة.',
    'app.pool.sel': 'السابح',
    'app.pool.all': 'كل السابحين الـ37',
    'app.pool.allu': 'نهاية التشغيل',
    'app.legend.active': 'نشط',
    'app.legend.sub': 'تحت السطح',
    'app.legend.out': 'خرج أو احتُجب',

    'app.th.id': 'المعرف',
    'app.th.maxsub': 'أطول غوصة',
    'app.th.ema': 'أعلى درجة غرق',
    'app.th.drown': 'إطارات «غرق»',
    'app.th.visible': 'مدة الظهور',
    'app.th.status': 'الحالة النهائية',
    'app.th.ep': 'الحلقة',
    'app.th.sw': 'السابح',
    'app.th.open': 'البداية',
    'app.th.dur': 'المدة تحت الماء',
    'app.th.out': 'النتيجة',
    'app.th.alarm': 'الإنذار',
    'app.th.resp': 'الاستجابة',

    'app.inc.h': 'سجل الحوادث',
    'app.inc.sub': 'حلقات أعيد بناؤها من أحداث التشغيل، مع الحوادث التي ينشئها تدريبك في هذا المتصفح.',
    'app.inc.t1': 'حوادث التشغيل',
    'app.inc.t2': 'حوادث التدريب',
    'app.inc.notice': 'أنتج هذا التشغيل 0 إنذار و0 حالة حرجة، فلم يصل أي حادث إلى مسار التنبيه. الصفوف أدناه حلقات غوص تابعها النظام، لا تنبيهات أرسلها.',
    'app.inc.h1': 'حلقات الغوص، مشتقة من 54 حدثًا',
    'app.inc.h1c': 'لم يصدر إنذار',
    'app.inc.h2': 'حوادث أنشأها تدريبك',
    'app.inc.h2c': 'هذا المتصفح فقط',
    'app.inc.foot': 'زمن الاستجابة لا معنى له قبل إرسال إنذار. ولم يُرسل أي إنذار، فتبقى الخانة فارغة.',
    'app.inc.empty': 'لا تدريب بعد. نفّذ واحدًا من شاشة التصعيد؛ يُحاكى داخل هذه الصفحة ولا يتصل بأحد.',

    'app.chain.h': 'التنبيه والتصعيد',
    'app.chain.sub': 'كيف يتحرك الحادث بعد أن يُطلقه النظام، وتدريب تستطيع تنفيذه. التدريب محاكاة داخل هذه الصفحة: لا بوت ولا بريد ولا ويب هوك ولا شخص.',
    'app.chain.chip': 'لا يُرسل شيء',
    'app.chain.flow': 'السلسلة خطوة بخطوة',
    'app.chain.s1': 'حِمل واحد لكل حدث، يُرسل خارج خيط الفيديو، وفيه معرّف الحادث والسابح ومنطقة المسبح ورمز موقَّع.',
    'app.chain.s2': 'Postgres يقيّد الحدث مرة واحدة، وجدول جوجل يتبعه. التسليم المكرر يُزال لا يُنبَّه به ثانية.',
    'app.chain.s3': 'يصل إلى المنقذ الإطارُ والسابح وزر مضمّن يحمل الرمز الموقَّع.',
    'app.chain.s4': 'إن لم يُقرّ أحد داخل النافذة ولم يعد السابح إلى السطح، يُنادى المشرف وبريده مرة واحدة.',
    'app.chain.s5': 'الضغطة تسجّل زمن الاستجابة وتغلق الصف. والضغطة بعد التصعيد تُحفظ كـCLOSED_LATE_ACK.',
    'app.chain.s6': 'ملخص للحادث، وملخص للتشغيل، يُكتبان ويُرسلان بالبريد.',

    'app.drill.h': 'تدريب التصعيد',
    'app.drill.chip': 'محاكاة محلية',
    'app.drill.idle': 'خامل',
    'app.drill.idlemsg': 'ابدأ تدريبًا لمشاهدة نافذة تصعيد مدتها 15 ثانية.',
    'app.drill.start': 'ابدأ التدريب',
    'app.drill.ack': 'إقرار',
    'app.drill.reset': 'إعادة',
    'app.drill.log0': 'لا تدريب جارٍ.',
    'app.drill.foot': 'النافذة هي 15 ثانية من قالب النشر، وتُعرض بسرعة ثلاثة أضعاف كي لا يستغرق التدريب دقيقة. ولا شيء يخرج من هذه الصفحة.',

    'app.model.h': 'الكاشف',
    'app.model.sub': 'ما يقيسه النموذج، على التقسيم الذي قيس عليه. هذه مقاييس كشف، وليس أي منها معدل إنذار.',
    'app.model.chip': 'YOLO26n · 2.56 مليون معامل',
    'app.m.params': 'المعاملات',
    'app.m.size': 'حجم الأوزان',
    'app.m.map': 'mAP@50، أفضل دورة',
    'app.m.recall': 'استدعاء الغرق',
    'app.m.speed': 'معدل المعالجة',
    'app.m.matrix': 'مصفوفة الالتباس في التحقق',
    'app.m.matrixcap': 'الصفوف ما توقّعه النموذج، والأعمدة ما كانت عليه المربعات فعلًا. الأعداد من docs/EVALUATION.md.',
    'app.m.bg': 'خلفية',
    'app.m.notice': 'دقة الإنذارات واستدعاؤها غير مقيسة في هذا المشروع كله، وهذه المقاييس لا تقوم مقامها. على تقسيم UDDD المثبَّت في ديسمبر، حيث يبدأ الاختبار بإطار واحد بعد آخر إطار تدريب، يبلغ نموذج مدرَّب على الغرق 0.812 لصنف الغرق. وعلى تقسيم أُعيد بناؤه بفاصل 432 إطارًا يبلغ النموذج نفسه 0.117 باستدعاء 0.000، وعلى تصوير المشروع 0.006، و0.000 مع مقاطع متطابقة. <span class="src" style="display:inline">docs/uddd-gap150-2026-12-21.md</span>',

    'app.swimmer': 'سابح',
    'app.frame': 'إطار',
    'app.state.active': 'نشط',
    'app.state.sub': 'تحت السطح',
    'app.state.exited': 'خرج',
    'app.state.occluded': 'محتجب',
    'app.out.surfaced': 'عاد إلى السطح',
    'app.out.under': 'ما زال تحت الماء',
    'app.out.lost': 'فُقد أثره',
    'app.alarm.none': 'لا شيء',
    'app.alarm.demo': 'عيّنة',
    'app.ev.start': 'بداية غوص',
    'app.ev.exit': 'خروج من الحدود',
    'app.ev.rec': 'عودة للسطح',
    'app.d.longest': 'أطول غوصة',
    'app.d.ema': 'أعلى درجة غرق',
    'app.d.visible': 'مدة الظهور',
    'app.d.drown': 'إطارات «غرق»',
    'app.d.episodes': 'حلقات الغوص',
    'app.d.raw': 'الهويات الخام المدمجة',
    'app.d.reason': 'سبب الاختفاء',
    'app.d.thresholds': 'العدّادان: 5.0 ثانية إنذارًا و10.0 حرجًا، وخط الخطر 0.35.',
    'app.drill.dispatched': 'أُرسل',
    'app.drill.escalated': 'صُعِّد',
    'app.drill.acked': 'أُقرّ',
    'app.drill.late': 'إقرار متأخر',
    'app.drill.dispatchedmsg': 'أُرسل إلى المنقذ. النافذة جارية.',
    'app.drill.escalatedmsg': 'لم يُقرّ أحد. صُعِّد إلى المشرف.',
    'app.drill.ackedmsg': 'أُقرّ. زمن الاستجابة',
    'app.drill.latemsg': 'إقرار متأخر. زمن الاستجابة',
    'app.drill.l1': 'أُنشئ الحادث وأُرسل إلى المنقذ (محاكاة)',
    'app.drill.l2': 'بدأت نافذة التصعيد: 15 ثانية',
    'app.drill.l3': 'انتهت النافذة: صُعِّد إلى المشرف (محاكاة)',
    'app.drill.l4': 'إقرار متأخر: CLOSED_LATE_ACK',
    'app.drill.l4b': 'أُقِرّ: CLOSED_ACKED',
    'app.drill.swimmer': 'سابح (عيّنة)'
  });

  /* English strings used by the console's own code. */
  Object.assign(N.S.en, {
    'app.alarm.none': 'none',
    'app.alarm.demo': 'sample',
    'app.det.pause': 'Pause',
    'app.det.play': 'Play',
    'app.det.st.loading': 'Loading the model, about 32 MB, once. On a slow connection this can take a while.',
    'app.det.st.loading2': 'Still downloading the model: it is a 32 MB file and the page is waiting for it. Nothing is broken.',
    'app.det.st.err': 'The model could not be loaded. The player still works.',
    'app.det.st.nowasm': 'This browser cannot run WebAssembly, so the detector is unavailable. The player still works.',
    'app.det.st.noclip': 'Load a clip first.',
    'app.det.st.nocam': 'Turn the camera on first.',
    'app.det.st.slow': 'This device is slow for the model: under 2 frames a second. Boxes update as fast as it can.',
    'app.det.st.run': 'The detector stopped: it failed on a frame.',
    'app.det.boxes': 'boxes',
    'app.det.honest': 'The project’s own YOLO26n detector, exported to ONNX and running in this tab on your CPU. Same weights as the recorded run. Source: docs/EVALUATION.md.',
    'app.det.honest.gpu': 'The project’s own YOLO26n detector, exported to ONNX and running in this tab on this device’s graphics card through WebGPU. Same weights as the recorded run. Source: docs/EVALUATION.md.',
    'app.det.gap': 'Recorded run: 19.69 ms per frame on a T4, 53.2 FPS. Here: this device’s CPU through WebAssembly, at the rate in the readout above.',
    'app.det.gap.gpu': 'Recorded run: 19.69 ms per frame on a T4 in PyTorch, 53.2 FPS. Here: the same weights through WebGPU on this device’s graphics card, at the rate in the readout above. Different hardware and a different runtime, so not the same measurement.',
    'app.det.be.auto': 'Auto',
    'app.det.be.cpu': 'CPU',
    'app.det.be.gpu': 'GPU',
    'app.det.st.nogpu': 'WebGPU is not available in this browser, so the detector stays off. Choose CPU or Auto to run it on the processor.',
    'app.det.st.gpufail': 'WebGPU did not finish a single frame on this device, so the detector stopped. Choose CPU or Auto.',
    'app.det.st.gpufellback': 'WebGPU did not finish a frame on this device, so the detector moved to the CPU on its own.',
    'app.det.state.swim': 'swimming',
    'app.det.state.drown': 'drowning?',
    'app.clip.chip.on': 'Your video · detector running here',
    'app.clip.note.on': 'The project’s detector is running in this tab, on your device. Frames never leave the browser: nothing is uploaded, stored or sent. What it draws is the raw detector’s opinion, one frame at a time: no tracking, no submersion clocks, no alarms.',
    'app.cam.chip.on': 'Browser camera · detector running here',
    'app.cam.note.on': 'The project’s detector is running on the camera stream inside this tab. Nothing is uploaded, stored or sent, and no lifeguard is watching this screen. What you see is the raw detector’s opinion: no tracking, no clocks.',
    'app.clip.none': 'No file loaded.',
    'app.clip.errtype': 'That file is not a video the browser can play. Try MP4, WebM or MOV.',
    'app.clip.errplay': 'The browser could not open that file.',
    'app.cam.idle': 'Camera off.',
    'app.cam.on': 'Camera running. Nothing is analysed.',
    'app.cam.stopped': 'Camera stopped.',
    'app.cam.starting': 'Asking for camera permission…',
    'app.cam.denied': 'Camera permission was refused. Allow it from the camera icon in the address bar, then try again.',
    'app.cam.nocam': 'No camera found on this device.',
    'app.cam.busy': 'The camera is in use by another app. Close it and try again.',
    'app.cam.insecure': 'The browser only allows the camera over https or localhost. Open the published site.',
    'app.cam.other': 'The camera could not be opened.',
    'app.frame': 'frame',
    'app.swimmer': 'swimmer',
    'app.state.active': 'Active',
    'app.state.sub': 'Submerged',
    'app.state.exited': 'Exited',
    'app.state.occluded': 'Occluded',
    'app.out.surfaced': 'Surfaced',
    'app.out.under': 'Still under at end',
    'app.out.lost': 'Track lost',
    'app.ev.start': 'Submersion',
    'app.ev.exit': 'Boundary exit',
    'app.ev.rec': 'Surfaced',
    'app.stream.empty': 'Press play, or drag the timeline, to read the events as the run produced them.',
    'app.m.bg': 'background',
    'app.d.longest': 'Longest submersion',
    'app.d.ema': 'Peak drown score',
    'app.d.visible': 'Visible',
    'app.d.drown': 'Drown frames',
    'app.d.episodes': 'Submersion episodes',
    'app.d.raw': 'Merged raw IDs',
    'app.d.reason': 'Disappearance',
    'app.d.thresholds': 'Clocks: 5.0 s warning, 10.0 s critical. High-risk line 0.35.',
    'app.drill.dispatched': 'Dispatched',
    'app.drill.escalated': 'Escalated',
    'app.drill.acked': 'Acknowledged',
    'app.drill.late': 'Late acknowledgement',
    'app.drill.dispatchedmsg': 'Dispatched to the lifeguard. The window is running.',
    'app.drill.escalatedmsg': 'Nobody acknowledged. Escalated to the supervisor.',
    'app.drill.ackedmsg': 'Acknowledged. Response',
    'app.drill.latemsg': 'Acknowledged after escalation. Response',
    'app.drill.l1': 'Incident created and dispatched (simulated)',
    'app.drill.l2': 'Escalation window started: 15 s',
    'app.drill.l3': 'Window expired: escalated to the supervisor (simulated)',
    'app.drill.l4': 'Late acknowledgement: CLOSED_LATE_ACK',
    'app.drill.l4b': 'Acknowledged: CLOSED_ACKED',
    'app.drill.swimmer': 'swimmer (sample)'
  });
})(window.NAJA);
