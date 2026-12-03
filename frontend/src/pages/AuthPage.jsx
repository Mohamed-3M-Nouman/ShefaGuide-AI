import { useState } from "react";
import { Navigate, useNavigate } from "react-router";
import { useApp } from "../context/appContext";

const inputClass =
  "w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none transition focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white";

function splitItems(value) {
  return value.split(/[،,]/).map((item) => item.trim()).filter(Boolean);
}

export default function AuthPage() {
  const navigate = useNavigate();
  const { authUser, authStatus, login, signup, continueAsGuest } = useApp();
  const [activeTab, setActiveTab] = useState("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [age, setAge] = useState("");
  const [gender, setGender] = useState("");
  const [chronicConditions, setChronicConditions] = useState("");
  const [allergies, setAllergies] = useState("");
  const [formNotice, setFormNotice] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);

  if (authStatus === "loading") {
    return (
      <main className="flex flex-1 items-center justify-center p-8" aria-live="polite">
        <p className="text-sm font-semibold text-slate-600 dark:text-slate-300">
          جارٍ التحقق من الجلسة...
        </p>
      </main>
    );
  }
  if (authStatus === "authenticated") {
    return <Navigate to={authUser.role === "admin" ? "/dashboard" : "/profile"} replace />;
  }

  function handleGuestStart() {
    continueAsGuest();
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
        ? await login({ email: email.trim(), password })
        : await signup({
            name: name.trim(),
            email: email.trim(),
            password,
            age: parsedAge,
            gender: gender || null,
            chronic_conditions: splitItems(chronicConditions),
            allergies: splitItems(allergies),
          });
      setPassword("");
      navigate(response.role === "admin" ? "/dashboard" : "/profile", { replace: true });
    } catch (error) {
      setFormNotice(error?.message || "تعذر إكمال تسجيل الدخول. حاول مرة أخرى.");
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
              <span>وضع الزائر متاح بدون تسجيل</span>
            </span>
            <h1 className="text-2xl font-black text-slate-900 dark:text-white">
              ابدأ الفرز الطبي بالطريقة المناسبة لك
            </h1>
            <p className="text-sm leading-7 text-slate-600 dark:text-slate-300">
              يمكنك متابعة الفرز كزائر، أو إنشاء حساب مريض لحفظ بيانات الحساب والملف الطبي
              على الخادم واستخدامها عند استعادة الجلسة.
            </p>
            <ul className="space-y-2 text-xs text-slate-700 dark:text-slate-300">
              <li>✓ إدخال نصي وصوتي باللهجة المصرية</li>
              <li>✓ بطاقة عرض للطبيب قابلة للطباعة</li>
              <li>✓ لا يتم تخزين كلمة المرور في المتصفح</li>
            </ul>
          </div>
          <button
            type="button"
            onClick={handleGuestStart}
            className="mt-6 w-full rounded-2xl bg-[#0D9488] px-5 py-3.5 text-sm font-extrabold text-white shadow-md shadow-teal-600/20 transition-colors hover:bg-teal-700"
          >
            المتابعة كزائر بدون بيانات
          </button>
        </section>

        <section className="rounded-3xl border border-slate-200 bg-white p-6 shadow-xs dark:border-slate-800 dark:bg-slate-900 sm:p-8 lg:col-span-3">
          <div className="flex items-center gap-2 rounded-2xl bg-slate-100 p-1.5 dark:bg-slate-800">
            {[
              { id: "login", label: "تسجيل الدخول" },
              { id: "signup", label: "إنشاء حساب مريض" },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setActiveTab(tab.id);
                  setFormNotice("");
                }}
                className={`flex-1 rounded-xl py-2.5 text-sm font-bold transition-all ${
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
                  <label htmlFor="auth-conditions" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">الأمراض المزمنة (افصل بينها بفاصلة)</label>
                  <input id="auth-conditions" className={inputClass} value={chronicConditions} onChange={(e) => setChronicConditions(e.target.value)} placeholder="السكري، ضغط الدم" />
                </div>
                <div>
                  <label htmlFor="auth-allergies" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">الحساسية (اختياري)</label>
                  <input id="auth-allergies" className={inputClass} value={allergies} onChange={(e) => setAllergies(e.target.value)} placeholder="البنسلين، المأكولات البحرية" />
                </div>
              </>
            )}

            <div>
              <label htmlFor="auth-email" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">البريد الإلكتروني</label>
              <input id="auth-email" className={`${inputClass} font-en`} type="email" dir="ltr" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required maxLength={254} />
            </div>
            <div>
              <label htmlFor="auth-password" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">كلمة المرور</label>
              <input id="auth-password" className={`${inputClass} font-en`} type="password" dir="ltr" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={activeTab === "login" ? "current-password" : "new-password"} required minLength={activeTab === "signup" ? 8 : 1} />
            </div>

            {formNotice && (
              <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-xs font-bold text-rose-800 dark:bg-rose-950/60 dark:text-rose-200">
                {formNotice}
              </p>
            )}

            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full rounded-2xl bg-[#4F46E5] px-5 py-3 text-sm font-bold text-white shadow-sm transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isSubmitting ? "جارٍ الاتصال بالخادم..." : activeTab === "login" ? "تسجيل الدخول" : "إنشاء الحساب"}
            </button>
          </form>
        </section>
      </div>
    </main>
  );
}
