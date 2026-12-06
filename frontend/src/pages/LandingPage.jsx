import { Link } from "react-router";
import { useApp } from "../context/appContext";

const FEATURES = [
  {
    icon: "🗣️",
    title: "فهم دقيق للعامية المصرية",
    desc: "يفهم وصف الأعراض باللهجة المصرية والفصحى ويحولها فوراً لتصنيف سريري موثوق دون تعقيد.",
    accent: "from-teal-500/15 to-emerald-500/10 border-teal-200 dark:border-teal-800/60",
  },
  {
    icon: "🎙️",
    title: "محادثة صوتية ثنائية الاتجاه",
    desc: "سجّل شكواك بصوتك واستمع إلى التوجيه الطبي والتنبيه الوقائي نطقاً بالعربية بضغطة زر.",
    accent: "from-indigo-500/15 to-violet-500/10 border-indigo-200 dark:border-indigo-800/60",
  },
  {
    icon: "📚",
    title: "مصادر طبية معتمدة عالمياً",
    desc: "كل توجيه غير طارئ مدعوم باستشهادات سريرية موثقة من NHS و WHO و Mayo Clinic.",
    accent: "from-sky-500/15 to-cyan-500/10 border-sky-200 dark:border-sky-800/60",
  },
  {
    icon: "🔒",
    title: "خصوصية وحماية البيانات",
    desc: "تُدار بيانات الحساب عبر واجهات مصادقة محمية؛ ويُحفظ سجل حسابك محليًا في هذا المتصفح فقط دون مزامنة مع الأجهزة الأخرى.",
    accent: "from-emerald-500/15 to-teal-500/10 border-emerald-200 dark:border-emerald-800/60",
  },
];

const URGENCY_LEVELS = [
  {
    level: 1,
    color: "#16A34A",
    badge: "bg-emerald-100 text-emerald-900 dark:bg-emerald-950/70 dark:text-emerald-300",
    title: "إحالة روتينية",
    desc: "حالة مستقرة يُنصح بحجز موعد اعتيادي لها في العيادة التخصصية.",
  },
  {
    level: 2,
    color: "#0284C7",
    badge: "bg-sky-100 text-sky-900 dark:bg-sky-950/70 dark:text-sky-300",
    title: "إحالة عاجلة",
    desc: "أعراض تتطلب كشفاً طبياً مبكراً خلال نفس اليوم أو 24 ساعة.",
  },
  {
    level: 3,
    color: "#EA580C",
    badge: "bg-orange-100 text-orange-900 dark:bg-orange-950/70 dark:text-orange-300",
    title: "حالة غير واضحة — راجع طبيباً",
    desc: "توجيه احترازي للفحص المباشر عند غموض الأعراض أو انقطاع الخدمة.",
  },
  {
    level: 4,
    color: "#DC2626",
    badge: "bg-red-100 text-red-900 dark:bg-red-950/70 dark:text-red-300",
    title: "طوارئ قصوى وإسعاف 123",
    desc: "تصعيد فوري عند رصد علامات الخطر الحرجة مع تنبيه لحظي للمشرف.",
  },
];

const PROCESS_STEPS = [
  {
    number: "1",
    title: "صف أعراضك بالصوت أو النص",
    description: "اكتب ما تشعر به أو اذكره بصوتك باللهجة المصرية.",
  },
  {
    number: "2",
    title: "الفرز الذكي ورصد علامات الخطر",
    description: "يحلل النظام وصفك ويعرض مستوى الأولوية والتنبيهات المناسبة.",
  },
  {
    number: "3",
    title: "بطاقة الطبيب وأقرب مستشفى",
    description: "راجع ملخص الحالة والخيارات المتاحة لمتابعة الرعاية.",
  },
];

const SYSTEM_HIGHLIGHTS = [
  { icon: "📍", title: "بيانات مستشفيات في 27 محافظة مصرية" },
  { icon: "🩺", title: "4 مستويات للفرز السريري" },
  { icon: "🔒", title: "الخصوصية أولوية في تصميم النظام" },
  { icon: "🗣️", title: "دعم اللهجة المصرية صوتاً وكتابة" },
];

export default function LandingPage() {
  const { authUser, authStatus } = useApp();
  const isPatient = authStatus === "authenticated" && authUser?.role === "patient";

  return (
    <main className="min-h-0 flex-1 overflow-y-auto bg-[#F8FAFC] dark:bg-[#0F172A]">
      <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6 sm:py-12 space-y-12">
        {/* Hero Section */}
        <section className="relative isolate overflow-hidden rounded-3xl border border-slate-200 bg-white p-6 shadow-sm sm:p-10 lg:p-12 dark:border-slate-800 dark:bg-slate-900">
          <div className="pointer-events-none absolute -top-24 -left-24 h-64 w-64 rounded-full bg-[#0D9488]/10 blur-3xl" />
          <div className="pointer-events-none absolute -bottom-24 -right-24 h-64 w-64 rounded-full bg-[#4F46E5]/10 blur-3xl" />

          <div className="relative flex flex-col gap-6 lg:flex-row lg:items-center lg:justify-between">
            <div className="max-w-2xl space-y-5">
              <div className="inline-flex flex-wrap items-center gap-2 rounded-full border border-teal-200 bg-teal-50 px-3.5 py-1 text-xs font-bold text-[#0D9488] dark:border-teal-800/70 dark:bg-teal-950/50 dark:text-teal-300">
                <span>✨</span>
                <span>منصة فرز سريري ذكية باللهجة المصرية</span>
                <span className="font-en text-[#4F46E5] dark:text-indigo-300">
                  • Voice STT/TTS
                </span>
              </div>

              <h1 className="text-2xl font-black leading-[1.25] text-slate-900 dark:text-white sm:text-4xl lg:text-5xl xl:text-6xl">
                <span className="block whitespace-nowrap">
                  توجيه طبي فوري وآمن
                </span>
                <span className="block bg-gradient-to-l from-[#0D9488] to-[#4F46E5] bg-clip-text text-transparent">
                  قبل زيارتك للطبيب
                </span>
              </h1>

              <p className="text-sm sm:text-base leading-8 text-slate-600 dark:text-slate-300">
                اشرح ما تشعر به كتابةً أو بصوتك بالعامية المصرية، وسيقوم{" "}
                <strong className="text-slate-900 dark:text-white">شفاء جايد</strong>{" "}
                برصد علامات الخطورة وتقديم توجيه مبدئي مدعوم بالمصادر الطبية، مع
                إمكانية تجهيز بطاقة عرض للطبيب. لا يغني النظام عن الفحص الطبي المباشر.
              </p>

              {/* Primary & Secondary CTAs */}
              <div className="flex flex-wrap items-center gap-3 pt-1">
                {isPatient ? (
                  <Link
                    to="/triage"
                    className="inline-flex min-h-12 items-center justify-center gap-2 rounded-2xl bg-[#0D9488] px-6 py-3.5 text-sm font-extrabold text-white shadow-md shadow-teal-600/20 transition-all hover:bg-teal-700 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-teal-200 sm:text-base dark:focus-visible:ring-teal-900"
                  >
                    <span>🩺</span>
                    <span>متابعة التقييم الطبي</span>
                  </Link>
                ) : (
                  <Link
                    to="/triage"
                    className="inline-flex min-h-12 items-center justify-center gap-2 rounded-2xl bg-[#0D9488] px-6 py-3.5 text-sm font-extrabold text-white shadow-md shadow-teal-600/20 transition-all hover:bg-teal-700 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-teal-200 sm:text-base dark:focus-visible:ring-teal-900"
                  >
                    <span>🩺</span>
                    <span>ابدأ تقييم أعراضك</span>
                  </Link>
                )}

                <Link
                  to={isPatient ? "/profile" : "/auth"}
                  className="inline-flex min-h-12 items-center justify-center gap-2 rounded-2xl border border-slate-300 bg-white px-5 py-3.5 text-sm font-bold text-slate-800 transition-colors hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-indigo-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700 dark:focus-visible:ring-indigo-950"
                >
                  <span>👤</span>
                  <span>{isPatient ? "الملف الطبي" : "تسجيل الدخول / إنشاء حساب"}</span>
                </Link>
              </div>
            </div>

            {/* Interactive Preview Card on Desktop */}
            <div className="w-full max-w-sm shrink-0 rounded-2xl border border-slate-200 bg-slate-50/90 p-5 shadow-inner dark:border-slate-800 dark:bg-slate-950/60">
              <div className="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-800">
                <span className="text-xs font-bold text-slate-500 dark:text-slate-400">
                  معاينة سريعة للفرز الذكي
                </span>
                <span className="rounded-full bg-[#4F46E5]/10 px-2.5 py-0.5 text-[11px] font-bold text-[#4F46E5] dark:text-indigo-300">
                  صوت + نص
                </span>
              </div>
              <div className="mt-4 space-y-3 text-xs">
                <div className="rounded-xl rounded-te-xs bg-[#0D9488] p-3 text-white shadow-xs">
                  &quot;عندي حرقان جامد في فم المعدة وصعوبة في البلع بقالي يومين&quot;
                </div>
                <div className="rounded-xl border-2 border-[#0284C7] bg-sky-50 p-3.5 text-sky-950 dark:bg-sky-950/40 dark:text-sky-100">
                  <div className="flex items-center justify-between">
                    <span className="rounded-full bg-sky-100 px-2 py-0.5 text-[10px] font-bold text-sky-900 dark:bg-sky-900 dark:text-sky-200">
                      إحالة عاجلة (المستوى 2)
                    </span>
                    <span className="font-en text-[10px] opacity-70">NHS Citation</span>
                  </div>
                  <p className="mt-2 font-extrabold text-sm">
                    عيادة الباطنة والجهاز الهضمي
                  </p>
                  <p className="mt-1 text-[11px] opacity-85 leading-5">
                    توجيه مبدئي مدعوم بدليل طبي مع إمكانية طباعة بطاقة الطبيب.
                  </p>
                </div>
              </div>
              <div className="mt-4 flex items-center justify-between gap-2 text-[11px]">
                {isPatient ? (
                  <>
                    <Link
                      to="/triage"
                      className="font-bold text-[#0D9488] hover:underline dark:text-teal-400"
                    >
                      مساحة الفرز ←
                    </Link>
                    <Link
                      to="/profile"
                      className="font-bold text-[#4F46E5] hover:underline dark:text-indigo-400"
                    >
                      الملف الطبي ←
                    </Link>
                  </>
                ) : (
                  <>
                    <Link
                      to="/profile"
                      className="font-bold text-[#0D9488] hover:underline dark:text-teal-400"
                    >
                      تجهيز الخزنة المؤقتة ←
                    </Link>
                    <Link
                      to="/auth"
                      className="font-bold text-[#4F46E5] hover:underline dark:text-indigo-400"
                    >
                      إنشاء حساب ←
                    </Link>
                  </>
                )}
              </div>
            </div>
          </div>
        </section>

        {/* 4 Core Feature Cards */}
        <section aria-label="المميزات الرئيسية">
          <div className="mb-5 flex flex-wrap items-end justify-between gap-2">
            <div>
              <h2 className="text-xl sm:text-2xl font-black text-slate-900 dark:text-white">
                لماذا شفاء جايد؟
              </h2>
              <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">
                تصميم طبي حديث يجمع بين دقة الفرز السريري وخصوصية المريض الكاملة
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {FEATURES.map((feat) => (
              <article
                key={feat.title}
                className={`rounded-2xl border bg-gradient-to-br p-5 shadow-xs transition-transform hover:-translate-y-0.5 ${feat.accent}`}
              >
                <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-white text-2xl shadow-xs dark:bg-slate-900">
                  {feat.icon}
                </div>
                <h3 className="mt-4 text-base font-extrabold text-slate-900 dark:text-white">
                  {feat.title}
                </h3>
                <p className="mt-2 text-xs sm:text-sm leading-6 text-slate-600 dark:text-slate-300">
                  {feat.desc}
                </p>
              </article>
            ))}
          </div>
        </section>

        {/* Semantic 4-Level Urgency Scale */}
        <section className="rounded-3xl border border-slate-200 bg-white p-6 sm:p-8 shadow-xs dark:border-slate-800 dark:bg-slate-900">
          <div className="flex flex-wrap items-center justify-between gap-3 mb-6">
            <div>
              <h2 className="text-lg sm:text-xl font-black text-slate-900 dark:text-white">
                مقياس الأولوية السريرية رباعي المستويات
              </h2>
              <p className="mt-1 text-xs sm:text-sm text-slate-500 dark:text-slate-400">
                تصنيف لوني واضح يساعد المريض والطبيب على استيعاب درجة الاستعجال من النظرة الأولى
              </p>
            </div>
            <Link
              to="/history"
              className="rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2 text-xs font-bold text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
            >
              📄 استعراض نماذج البطاقات
            </Link>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {URGENCY_LEVELS.map((u) => (
              <div
                key={u.level}
                className="rounded-2xl border border-slate-200 bg-slate-50/70 p-4 dark:border-slate-800 dark:bg-slate-950/60"
              >
                <div className="flex items-center justify-between">
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${u.badge}`}
                  >
                    المستوى {u.level}
                  </span>
                  <span
                    className="h-3 w-3 rounded-full"
                    style={{ backgroundColor: u.color }}
                  />
                </div>
                <h3 className="mt-3 text-sm font-extrabold text-slate-900 dark:text-white">
                  {u.title}
                </h3>
                <p className="mt-1 text-xs leading-5 text-slate-600 dark:text-slate-400">
                  {u.desc}
                </p>
              </div>
            ))}
          </div>
        </section>

        <section
          aria-labelledby="how-it-works-title"
          className="rounded-3xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900 sm:p-8"
        >
          <div className="mb-5">
            <h2
              id="how-it-works-title"
              className="text-lg font-black text-slate-900 dark:text-white sm:text-xl"
            >
              كيف يعمل شفاء جايد في 3 خطوات؟
            </h2>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400 sm:text-sm">
              خطوات واضحة من وصف الأعراض إلى تجهيز ملخص لمراجعته مع الطبيب.
            </p>
          </div>

          <ol className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {PROCESS_STEPS.map((step) => (
              <li
                key={step.number}
                className="rounded-2xl border border-slate-200 bg-slate-50/70 p-4 dark:border-slate-800 dark:bg-slate-950/60"
              >
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#0D9488]/10 text-sm font-black text-[#0D9488] dark:bg-teal-900/50 dark:text-teal-300">
                  {step.number}
                </span>
                <h3 className="mt-3 text-sm font-extrabold text-slate-900 dark:text-white">
                  {step.title}
                </h3>
                <p className="mt-1 text-xs leading-5 text-slate-600 dark:text-slate-400">
                  {step.description}
                </p>
              </li>
            ))}
          </ol>
        </section>

        <section aria-label="مؤشرات ومزايا النظام">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {SYSTEM_HIGHLIGHTS.map((item) => (
              <article
                key={item.title}
                className="flex items-center gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-900"
              >
                <span
                  aria-hidden="true"
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-teal-50 text-xl dark:bg-teal-950/60"
                >
                  {item.icon}
                </span>
                <h3 className="text-sm font-extrabold leading-5 text-slate-900 dark:text-white">
                  {item.title}
                </h3>
              </article>
            ))}
          </div>

          <div className="mt-5 flex flex-col items-center justify-between gap-4 rounded-3xl border border-teal-200 bg-gradient-to-l from-teal-50 to-indigo-50 p-6 text-center dark:border-teal-900/70 dark:from-teal-950/50 dark:to-indigo-950/40 sm:flex-row sm:text-right">
            <div>
              <h2 className="text-lg font-black text-slate-900 dark:text-white">
                ابدأ بوصف ما تشعر به
              </h2>
              <p className="mt-1 text-xs leading-5 text-slate-600 dark:text-slate-300 sm:text-sm">
                التقييم مبدئي ولا يغني عن استشارة الطبيب أو خدمات الطوارئ.
              </p>
            </div>
            <Link
              to="/triage"
              className="inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-xl bg-[#0D9488] px-5 py-3 text-sm font-extrabold text-white transition-colors hover:bg-teal-700 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-teal-200 dark:focus-visible:ring-teal-900"
            >
              ابدأ التقييم الذكي ←
            </Link>
          </div>
        </section>
      </div>
    </main>
  );
}
