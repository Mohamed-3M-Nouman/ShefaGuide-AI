import { useState } from "react";
import { useNavigate } from "react-router";
import { useApp } from "../context/appContext";

const CHRONIC_OPTIONS = [
  "السكري",
  "ضغط الدم المرتفع",
  "الربو / حساسية الصدر",
  "أمراض القلب",
  "اضطرابات الغدة الدرقية",
  "أمراض الكلى",
];

const GOVERNORATES = [
  "",
  "القاهرة",
  "الجيزة",
  "الإسكندرية",
  "الدقهلية",
  "الشرقية",
  "القليوبية",
  "المنوفية",
  "الغربية",
  "البحيرة",
  "كفر الشيخ",
  "دمياط",
  "بورسعيد",
  "الإسماعيلية",
  "السويس",
  "شمال سيناء",
  "جنوب سيناء",
  "بني سويف",
  "الفيوم",
  "أسيوط",
  "الوادي الجديد",
  "سوهاج",
  "قنا",
  "الأقصر",
  "أسوان",
  "البحر الأحمر",
  "مطروح",
  "المنيا",
  "أخرى",
];

export default function ProfileVaultPage() {
  const navigate = useNavigate();
  const {
    patientVault,
    updatePatientVault,
    clearPatientVault,
    authUser,
    authStatus,
    workspaceSyncStatus,
    workspaceSyncError,
  } = useApp();
  const isRegisteredPatient = authUser?.role === "patient";
  const [savedNotice, setSavedNotice] = useState(false);

  const customConditions = (patientVault.chronicConditions || []).filter(
    (c) => !CHRONIC_OPTIONS.includes(c)
  );

  function toggleCondition(condition) {
    const current = patientVault.chronicConditions || [];
    const exists = current.includes(condition);
    const next = exists
      ? current.filter((c) => c !== condition)
      : [...current, condition];
    updatePatientVault({ chronicConditions: next });
    setSavedNotice(false);
  }

  function handleWipeVault() {
    clearPatientVault();
    setSavedNotice(false);
  }

  function handleSaveAndProceed(event) {
    event.preventDefault();
    setSavedNotice(true);
    navigate("/triage");
  }

  return (
    <main className="min-h-0 flex-1 overflow-y-auto bg-[#F8FAFC] dark:bg-[#0F172A] px-4 py-8">
      <div className="mx-auto max-w-3xl space-y-6">
        {/* Prominent Green Zero-PHI In-Memory Vault Banner */}
        <section className="rounded-3xl border-2 border-emerald-400 bg-emerald-50 p-5 sm:p-6 text-emerald-950 shadow-xs dark:border-emerald-700 dark:bg-emerald-950/50 dark:text-emerald-100">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex items-start gap-3">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-emerald-600 text-white text-xl shadow-xs">
                🛡️
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="text-lg sm:text-xl font-black">
                    الملف الصحي للمريض
                  </h1>
                  <span className="rounded-full bg-emerald-200 px-2.5 py-0.5 text-[11px] font-bold text-emerald-900 dark:bg-emerald-900 dark:text-emerald-200">
                    {isRegisteredPatient ? "حساب مريض" : "على هذا الجهاز"}
                  </span>
                </div>
                <p className="mt-1.5 text-xs sm:text-sm leading-6 opacity-90">
                  {isRegisteredPatient
                    ? workspaceSyncStatus === "syncing"
                      ? "جارٍ مزامنة الملف الطبي والمحادثات مع قاعدة بيانات الحساب."
                      : workspaceSyncStatus === "error"
                        ? workspaceSyncError || "تعذرت مزامنة بيانات الحساب."
                        : "يُحفظ الملف الطبي والمحادثات في قاعدة بيانات الحساب لتظهر بعد تسجيل الدخول من جهاز آخر."
                    : "يُحفظ الملف الطبي وسجل الجلسات محلياً في هذا المتصفح فقط، ولا يُرفع إلى الخادم."}
                </p>
                {isRegisteredPatient && (
                  <p className="mt-1 text-[11px] leading-5 opacity-85">
                    قد تتضمن المحادثات نصوصاً صحية أو تعريفية كتبتها؛ لا تدخل معلومات لا ترغب في حفظها.
                  </p>
                )}
              </div>
            </div>

            <button
              type="button"
              onClick={handleWipeVault}
              className="shrink-0 rounded-xl border border-rose-300 bg-white px-4 py-2 text-xs font-extrabold text-rose-700 shadow-xs hover:bg-rose-50 dark:border-rose-700 dark:bg-slate-900 dark:text-rose-300 dark:hover:bg-rose-950/60 transition-colors cursor-pointer"
            >
              🗑️ مسح بياناتي فوراً
            </button>
          </div>
        </section>

        {/* Optional Non-Identifying Context Form */}
        <form
          onSubmit={handleSaveAndProceed}
          className="rounded-3xl border border-slate-200 bg-white p-6 sm:p-8 shadow-xs space-y-6 dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label
                htmlFor="vault-age"
                className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300"
              >
                الفئة العمرية / العمر
              </label>
              <input
                id="vault-age"
                type="text"
                value={patientVault.age}
                onChange={(e) => updatePatientVault({ age: e.target.value })}
                placeholder="مثال: 34 سنة"
                autoComplete="off"
                className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 outline-none focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
              />
            </div>

            <div>
              <label
                htmlFor="vault-gender"
                className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300"
              >
                النوع
              </label>
              <select
                id="vault-gender"
                value={patientVault.gender}
                onChange={(e) => updatePatientVault({ gender: e.target.value })}
                className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 outline-none focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
              >
                <option value="">غير محدد</option>
                <option value="ذكر">ذكر</option>
                <option value="أنثى">أنثى</option>
              </select>
            </div>

            <div>
              <label
                htmlFor="vault-gov"
                className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300"
              >
                المحافظة (اختياري)
              </label>
              <select
                id="vault-gov"
                value={patientVault.governorate}
                onChange={(e) =>
                  updatePatientVault({ governorate: e.target.value })
                }
                className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 outline-none focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
              >
                {GOVERNORATES.map((g) => (
                  <option key={g || "none"} value={g}>
                    {g || "غير محدد"}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Chronic Conditions Chips */}
          <div>
            <span className="mb-2 block text-xs font-bold text-slate-700 dark:text-slate-300">
              حالات مزمنة (تظهر فقط في بطاقة العرض على الطبيب أثناء الجلسة):
            </span>
            <div className="flex flex-wrap gap-2">
              {CHRONIC_OPTIONS.map((item) => {
                const selected = (patientVault.chronicConditions || []).includes(item);
                return (
                  <button
                    key={item}
                    type="button"
                    onClick={() => toggleCondition(item)}
                    className={`rounded-full border px-3.5 py-1.5 text-xs font-bold transition-colors cursor-pointer ${
                      selected
                        ? "border-[#0D9488] bg-[#0D9488] text-white shadow-xs"
                        : "border-slate-300 bg-slate-50 text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700"
                    }`}
                  >
                    {selected ? `✓ ${item}` : item}
                  </button>
                );
              })}
              {customConditions.map((item, idx) => (
                <button
                  key={`custom-${item}-${idx}`}
                  type="button"
                  onClick={() => toggleCondition(item)}
                  aria-label={`إزالة ${item}`}
                  className="rounded-full border border-[#0D9488] bg-[#0D9488] px-3.5 py-1.5 text-xs font-bold text-white shadow-xs transition-colors hover:bg-teal-700 cursor-pointer"
                >
                  {`✓ ${item} ✕`}
                </button>
              ))}
            </div>
          </div>

          {/* Allergies */}
          <div>
            <label
              htmlFor="vault-allergies"
              className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300"
            >
              حساسية معروفة (أدوية أو أطعمة — اختياري)
            </label>
            <input
              id="vault-allergies"
              type="text"
              value={patientVault.allergies}
              onChange={(e) =>
                updatePatientVault({ allergies: e.target.value })
              }
              placeholder="مثال: حساسية من البنسلين أو المأكولات البحرية"
              autoComplete="off"
              className="w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
            />
          </div>

          <div>
            <label
              htmlFor="vault-medications"
              className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300"
            >
              الأدوية الحالية (اختياري، افصل بينها بفاصلة)
            </label>
            <input
              id="vault-medications"
              type="text"
              value={(patientVault.medications || []).join("، ")}
              onChange={(event) =>
                updatePatientVault({
                  medications: event.target.value
                    .split(/[،,]/)
                    .map((item) => item.trim())
                    .filter(Boolean),
                })
              }
              placeholder="مثال: دواء موصوف من الطبيب"
              autoComplete="off"
              className="w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
            />
          </div>

          {savedNotice && (
            <p className="rounded-xl bg-emerald-50 px-4 py-2 text-xs font-bold text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200">
              ✓ تم تحديث الملف.{" "}
              {authStatus === "authenticated"
                ? "ستظهر حالة المزامنة في أعلى الصفحة."
                : "سيُحفظ محلياً على هذا الجهاز."}
            </p>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 pt-4 dark:border-slate-800">
            <button
              type="button"
              onClick={handleWipeVault}
              className="rounded-xl border border-slate-300 px-4 py-2.5 text-xs sm:text-sm font-bold text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800 cursor-pointer"
            >
              مسح بياناتي فوراً
            </button>
            <button
              type="submit"
              className="rounded-2xl bg-[#0D9488] px-6 py-3 text-xs sm:text-sm font-extrabold text-white shadow-sm hover:bg-teal-700 transition-colors cursor-pointer"
            >
              {authStatus === "authenticated"
                ? "حفظ الملف الطبي والانتقال للتقييم ←"
                : "حفظ في الذاكرة المؤقتة والانتقال للفرز ←"}
            </button>
          </div>
        </form>
      </div>
    </main>
  );
}
