import { useState, useCallback } from "react";
import { Navigate, useNavigate } from "react-router";
import { useApp } from "../context/appContext";
import {
  EGYPT_GOVERNORATE_COORDS,
  requestBrowserLocation,
} from "../utils/geolocation";

const inputClass =
  "w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none transition focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white";

function splitItems(value) {
  return value.split(/[،,]/).map((item) => item.trim()).filter(Boolean);
}

export default function AuthPage() {
  const navigate = useNavigate();
  const { authUser, authStatus, login, signup, continueAsGuest, updatePatientVault } = useApp();
  const [activeTab, setActiveTab] = useState("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [age, setAge] = useState("");
  const [gender, setGender] = useState("");
  const [chronicConditions, setChronicConditions] = useState("");
  const [allergies, setAllergies] = useState("");
  const [governorate, setGovernorate] = useState("");
  const [coords, setCoords] = useState(null);
  const [geoStatus, setGeoStatus] = useState(() =>
    typeof navigator === "undefined" || !navigator.geolocation ? "unsupported" : "idle"
  ); // idle | locating | granted | denied | timeout | unavailable | unsupported
  const [geoErrorMsg, setGeoErrorMsg] = useState("");
  const [formNotice, setFormNotice] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);

  const applyGeoPosition = useCallback(
    (nextCoords) => {
      setCoords(nextCoords);
      setGeoStatus("granted");
      setGeoErrorMsg("");
      updatePatientVault(nextCoords);
    },
    [updatePatientVault]
  );

  const requestLocation = useCallback(async () => {
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setGeoStatus("unsupported");
      setGeoErrorMsg("متصفحك الحالي لا يدعم خدمة تحديد الموقع (GPS). يمكنك المتابعة بشكل طبيعي.");
      return;
    }
    setGeoStatus("locating");
    setGeoErrorMsg("");
    try {
      const nextCoords = await requestBrowserLocation();
      applyGeoPosition(nextCoords);
    } catch (error) {
      if (error?.code === 1) {
        setGeoStatus("denied");
        setGeoErrorMsg(
          "تم رفض إذن الموقع الجغرافي. يمكنك المتابعة بشكل طبيعي أو تفعيل الإذن من إعدادات المتصفح لاحقاً."
        );
      } else if (error?.code === 3) {
        setGeoStatus("timeout");
        setGeoErrorMsg(
          "انتهت مهلة تحديد الموقع الجغرافي. يمكنك المحاولة مرة أخرى أو المتابعة بدون GPS."
        );
      } else {
        setGeoStatus("unavailable");
        setGeoErrorMsg(
          "تعذر تحديد موقعك الجغرافي حالياً. تأكد من تفعيل خدمة الموقع وحاول مرة أخرى."
        );
      }
    }
  }, [applyGeoPosition]);

  if (authStatus === "loading") {
    return (
      <main className="flex flex-1 items-center justify-center p-8" aria-live="polite">
        <p className="text-sm font-semibold text-slate-600 dark:text-slate-300">
          جاري التحقق من الجلسة...
        </p>
      </main>
    );
  }
  if (authStatus === "authenticated") {
    return <Navigate to={authUser.role === 'admin' ? '/dashboard' : activeTab === 'signup' ? '/profile' : '/'} replace />;
  }

  function handleGuestStart() {
    continueAsGuest();
    if (coords) {
      updatePatientVault(coords);
    }
    navigate("/triage");
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (isSubmitting) return;
    setFormNotice("");
    if (!email.trim() || !password) {
      setFormNotice("يرجى إدخال البريد الإلكتروني وكلمة المرور.");
      return;
    }
    if (activeTab === "signup" && name.trim().length < 2) {
      setFormNotice("يرجى إدخال اسم صحيح لا يقل عن حرفين.");
      return;
    }
    const parsedAge = age.trim() ? Number(age) : null;
    if (activeTab === "signup" && parsedAge !== null &&
        (!Number.isInteger(parsedAge) || parsedAge < 0 || parsedAge > 130)) {
      setFormNotice("يرجى إدخال عمر صحيح بين 0 و130.");
      return;
    }

    setIsSubmitting(true);
    try {
      const response = activeTab === "login"
        ? await login({ email: email.trim(), password, coords })
        : await signup({
            name: name.trim(),
            email: email.trim(),
            password,
            age: parsedAge,
            gender: gender || null,
            chronic_conditions: splitItems(chronicConditions),
            allergies: splitItems(allergies),
          });
      if (activeTab === "signup" && governorate) {
        updatePatientVault({ governorate });
      }
      setPassword("");
      setShowPassword(false);
      navigate(response.role === 'admin' ? '/dashboard' : activeTab === 'signup' ? '/profile' : '/', { replace: true });
    } catch (error) {
      setFormNotice(error?.message || "تعذر إتمام العملية بنجاح. حاول مرة أخرى.");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <main className="min-h-0 flex-1 overflow-y-auto bg-[#F8FAFC] px-4 py-8 dark:bg-[#0F172A] sm:py-12">
      <div className="mx-auto grid max-w-5xl grid-cols-1 gap-6 lg:grid-cols-5">
        <section className="flex flex-col justify-between rounded-3xl border-2 border-[#0D9488] bg-gradient-to-b from-teal-50 to-white p-6 shadow-sm dark:from-teal-950/50 dark:to-slate-900 lg:col-span-2">
          <div className="space-y-4">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-100 px-3 py-1 text-xs font-bold text-emerald-900 dark:bg-emerald-950 dark:text-emerald-300">
              <span>🔒</span>
              <span>وضع الزائر بدون إنشاء حساب</span>
            </span>
            <h1 className="text-2xl font-black text-slate-900 dark:text-white">
              ابدأ الفرز الطبي السريع والمباشر الآن
            </h1>
            <p className="text-sm leading-7 text-slate-600 dark:text-slate-300">
              يمكنك البدء فوراً كزائر دون تسجيل بيانات شخصية مع الحفاظ على تجربة الفرز الذكي
              وتوجيه المستشفيات حسب موقعك GPS أو من خلال حسابك الشخصي.
            </p>
            <ul className="space-y-2 text-xs text-slate-700 dark:text-slate-300">
              <li>• فرز سريري فوري باللهجة المصرية</li>
              <li>• ترشيح أقرب 3 مستشفيات عبر موقع GPS</li>
              <li>• حفظ السجل والملف الطبي للحسابات</li>
              <li>• لا يتم حفظ بيانات شخصية في وضع الزائر</li>
            </ul>
          </div>
          <button
            type="button"
            onClick={handleGuestStart}
            className="mt-6 w-full rounded-2xl bg-[#0D9488] px-5 py-3.5 text-sm font-extrabold text-white shadow-md shadow-teal-600/20 transition-colors hover:bg-teal-700 cursor-pointer"
          >
            الاستمرار كزائر بدون حساب
          </button>
        </section>

        <section className="rounded-3xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900 sm:p-8 lg:col-span-3">
          <div className="flex items-center gap-2 rounded-2xl bg-slate-100 p-1.5 dark:bg-slate-800">
            {[
              { id: "login", label: "تسجيل الدخول" },
              { id: "signup", label: "إنشاء حساب جديد" },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setActiveTab(tab.id);
                  setFormNotice("");
                  setShowPassword(false);
                }}
                className={`flex-1 rounded-xl py-2.5 text-sm font-bold transition-all cursor-pointer ${
                  activeTab === tab.id
                    ? "bg-white text-slate-900 shadow-xs dark:bg-slate-900 dark:text-white"
                    : "text-slate-600 hover:text-slate-900 dark:text-slate-300"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <form onSubmit={handleSubmit} className="mt-5 space-y-4">
            {activeTab === "signup" && (
              <>
                <div>
                  <label htmlFor="auth-name" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                    الاسم
                  </label>
                  <input id="auth-name" className={inputClass} value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" required minLength={2} maxLength={120} />
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label htmlFor="auth-age" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">العمر (اختياري)</label>
                    <input id="auth-age" className={inputClass} type="number" min="0" max="130" value={age} onChange={(e) => setAge(e.target.value)} />
                  </div>
                  <div>
                    <label htmlFor="auth-gender" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">النوع (اختياري)</label>
                    <select id="auth-gender" className={inputClass} value={gender} onChange={(e) => setGender(e.target.value)}>
                      <option value="">غير محدد</option>
                      <option value="male">ذكر</option>
                      <option value="female">أنثى</option>
                    </select>
                  </div>
                </div>
                <div>
                  <label htmlFor="auth-conditions" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">أمراض مزمنة (مفصولة بفاصلة)</label>
                  <input id="auth-conditions" className={inputClass} value={chronicConditions} onChange={(e) => setChronicConditions(e.target.value)} placeholder="السكري، ضغط الدم" />
                </div>
                <div>
                  <label htmlFor="auth-allergies" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">حساسية (اختياري)</label>
                  <input id="auth-allergies" className={inputClass} value={allergies} onChange={(e) => setAllergies(e.target.value)} placeholder="بنسلين، أسبرين، فول سوداني" />
                </div>
                <div>
                  <label htmlFor="auth-governorate" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">المحافظة (اختياري)</label>
                  <select
                    id="auth-governorate"
                    className={inputClass}
                    value={governorate}
                    onChange={(e) => setGovernorate(e.target.value)}
                  >
                    <option value="">اختر المحافظة...</option>
                    {EGYPT_GOVERNORATE_COORDS.map((gov) => (
                      <option key={gov.id} value={gov.label}>
                        {gov.label}
                      </option>
                    ))}
                  </select>
                </div>
              </>
            )}

            <div>
              <label htmlFor="auth-email" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">البريد الإلكتروني</label>
              <input id="auth-email" className={`${inputClass} font-en`} type="email" dir="ltr" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required maxLength={254} />
            </div>
            <div>
              <label htmlFor="auth-password" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">كلمة المرور</label>
              <div className="relative">
                <input id="auth-password" className={`${inputClass} pr-12 font-en`} type={showPassword ? "text" : "password"} dir="ltr" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={activeTab === "login" ? "current-password" : "new-password"} required minLength={activeTab === "signup" ? 8 : 1} />
                <button
                  type="button"
                  onClick={() => setShowPassword((visible) => !visible)}
                  aria-label={showPassword ? "إخفاء كلمة المرور" : "إظهار كلمة المرور"}
                  aria-pressed={showPassword}
                  title={showPassword ? "إخفاء كلمة المرور" : "إظهار كلمة المرور"}
                  className="absolute inset-y-0 right-3 flex items-center text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white cursor-pointer"
                >
                  <svg
                    xmlns="http://www.w3.org/2000/svg"
                    width="19"
                    height="19"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    {showPassword ? (
                      <>
                        <path d="M3 3l18 18" />
                        <path d="M10.6 10.6a2 2 0 0 0 2.8 2.8" />
                        <path d="M9.9 5.2A10.7 10.7 0 0 1 12 5c5 0 8.3 4.5 9 7-.3 1.1-1 2.2-2 3.2" />
                        <path d="M6.2 6.2C4.4 7.4 3.3 9.3 3 12c.5 2.1 3.7 7 9 7 1.3 0 2.5-.3 3.5-.8" />
                      </>
                    ) : (
                      <>
                        <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z" />
                        <circle cx="12" cy="12" r="3" />
                      </>
                    )}
                  </svg>
                </button>
              </div>
            </div>

            {/* On-Demand GPS Location Capture Banner (Strictly Client-Side, Signup Only) */}
            {activeTab === "signup" && (
            <div className="rounded-2xl border border-teal-200/80 bg-teal-50/60 p-3.5 dark:border-teal-800/60 dark:bg-teal-950/30">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-bold text-slate-800 dark:text-slate-200">
                  <span>📍</span>
                  <span>
                    {geoStatus === "granted" && coords
                      ? "تم تحديد موقعك الجغرافي محلياً بنجاح (يُستخدم فقط لترشيح أقرب المستشفيات)"
                      : geoStatus === "locating"
                      ? "جاري تحديد موقعك الجغرافي (GPS)..."
                      : geoStatus === "unsupported"
                      ? "متصفحك لا يدعم خدمة الموقع الجغرافي GPS"
                      : "اختياري: حدد موقعك الجغرافي لترشيح أقرب 3 مستشفيات عند الحاجة"}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={requestLocation}
                  disabled={geoStatus === "locating" || geoStatus === "unsupported"}
                  className="rounded-xl border border-teal-300 bg-white px-3 py-1 text-xs font-bold text-[#0D9488] hover:bg-teal-50 dark:border-teal-700 dark:bg-slate-900 dark:text-teal-300 cursor-pointer disabled:opacity-50"
                >
                  {geoStatus === "granted" ? "📍 تحديث موقعي GPS" : "📍 تحديد موقعي GPS"}
                </button>
              </div>
              {geoErrorMsg && (
                <p
                  role="status"
                  className="mt-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] font-semibold text-amber-900 dark:bg-amber-950/50 dark:text-amber-200"
                >
                  {geoErrorMsg}
                </p>
              )}
            </div>
            )}

            {formNotice && (
              <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-xs font-bold text-rose-800 dark:bg-rose-950/60 dark:text-rose-200">
                {formNotice}
              </p>
            )}

            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full rounded-2xl bg-[#4F46E5] px-5 py-3 text-sm font-bold text-white shadow-sm transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer"
            >
              {isSubmitting ? "جاري تنفيذ الطلب..." : activeTab === "login" ? "تسجيل الدخول" : "إنشاء الحساب"}
            </button>
          </form>
        </section>
      </div>
    </main>
  );
}
