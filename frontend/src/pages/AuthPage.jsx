import { useState, useCallback } from "react";
import { Navigate, useNavigate } from "react-router";
import { useApp } from "../context/appContext";
import {
  EGYPT_GOVERNORATE_COORDS,
  requestBrowserLocation,
} from "../utils/geolocation";
import {
  requestPasswordResetOtp,
  resetPasswordWithOtp,
  resendEmailVerification,
  verifyEmailWithOtp,
} from "../services/api";

const EMAIL_NOT_VERIFIED_CODE = "EMAIL_NOT_VERIFIED";

const inputClass =
  "w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none transition focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white";

function splitItems(value) {
  return value.split(/[،,]/).map((item) => item.trim()).filter(Boolean);
}

export default function AuthPage() {
  const navigate = useNavigate();
  const { authUser, authStatus, login, signup, applyAuthResponse, continueAsGuest, updatePatientVault } = useApp();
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
  const [resetMode, setResetMode] = useState(null); // null | "request" | "verify"
  const [verifyMode, setVerifyMode] = useState(false); // account email verification step
  const [verifyOtp, setVerifyOtp] = useState("");
  const [verifyStatusMsg, setVerifyStatusMsg] = useState("");
  const [resetOtp, setResetOtp] = useState("");
  const [resetNewPassword, setResetNewPassword] = useState("");
  const [resetSuccessMsg, setResetSuccessMsg] = useState("");
  const [resetStatusMsg, setResetStatusMsg] = useState("");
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

  async function handleRequestResetOtp(event) {
    event.preventDefault();
    if (isSubmitting) return;
    setFormNotice("");
    setResetStatusMsg("");
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setFormNotice("يرجى إدخال البريد الإلكتروني أولاً.");
      return;
    }
    setIsSubmitting(true);
    try {
      const res = await requestPasswordResetOtp({ email: trimmedEmail });
      setResetStatusMsg(
        res?.message || "إذا كان البريد الإلكتروني مسجلاً لدينا، فقد تم إرسال رمز التحقق المكون من 6 أرقام."
      );
      setResetOtp("");
      setResetNewPassword("");
      setResetMode("verify");
    } catch (error) {
      setFormNotice(error?.message || "تعذر إرسال رمز التحقق. حاول مرة أخرى.");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleConfirmResetPassword(event) {
    event.preventDefault();
    if (isSubmitting) return;
    setFormNotice("");
    const trimmedEmail = email.trim();
    const trimmedOtp = resetOtp.trim();
    if (!/^\d{6}$/.test(trimmedOtp)) {
      setFormNotice("يرجى إدخال رمز تحقق صحيح مكون من 6 أرقام.");
      return;
    }
    if (resetNewPassword.length < 8) {
      setFormNotice("يجب أن تتكون كلمة المرور الجديدة من 8 أحرف على الأقل.");
      return;
    }
    setIsSubmitting(true);
    try {
      const res = await resetPasswordWithOtp({
        email: trimmedEmail,
        otp: trimmedOtp,
        new_password: resetNewPassword,
      });
      setResetMode(null);
      setActiveTab("login");
      setPassword("");
      setResetOtp("");
      setResetNewPassword("");
      setShowPassword(false);
      setResetStatusMsg("");
      setResetSuccessMsg(
        res?.message || "تم تحديث كلمة المرور بنجاح. يمكنك تسجيل الدخول الآن."
      );
    } catch (error) {
      setFormNotice(error?.message || "رمز التحقق غير صحيح أو منتهي الصلاحية.");
    } finally {
      setIsSubmitting(false);
    }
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
      if (activeTab === "login") {
        const response = await login({ email: email.trim(), password, coords });
        setPassword("");
        setShowPassword(false);
        navigate(response.role === 'admin' ? '/dashboard' : '/', { replace: true });
      } else {
        const response = await signup({
          name: name.trim(),
          email: email.trim(),
          password,
          age: parsedAge,
          gender: gender || null,
          chronic_conditions: splitItems(chronicConditions),
          allergies: splitItems(allergies),
        });
        if (governorate) {
          updatePatientVault({ governorate });
        }
        setPassword("");
        setShowPassword(false);
        if (response?.verification_required) {
          if (response.email) {
            setEmail(response.email);
          }
          setVerifyMode(true);
          setVerifyOtp("");
          setFormNotice("");
          setVerifyStatusMsg(
            response.message ||
              "تم إنشاء حسابك. أدخل رمز التحقق المرسل إلى بريدك الإلكتروني لتفعيل الحساب."
          );
        } else if (response?.access_token) {
          navigate(response.role === 'admin' ? '/dashboard' : '/profile', { replace: true });
        } else {
          setFormNotice("استجابة المصادقة من الخادم غير مكتملة.");
        }
      }
    } catch (error) {
      if (error?.status === 403 && error?.detail?.code === EMAIL_NOT_VERIFIED_CODE) {
        setVerifyMode(true);
        setVerifyOtp("");
        setFormNotice("");
        setVerifyStatusMsg(
          error.detail.message ||
            "يجب تأكيد بريدك الإلكتروني أولاً. أدخل رمز التحقق المرسل إلى بريدك."
        );
      } else {
        setFormNotice(error?.message || "تعذر إتمام العملية بنجاح. حاول مرة أخرى.");
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleVerifyEmail(event) {
    event.preventDefault();
    if (isSubmitting) return;
    setFormNotice("");
    const trimmedOtp = verifyOtp.trim();
    if (!/^\d{6}$/.test(trimmedOtp)) {
      setFormNotice("يرجى إدخال رمز تحقق صحيح مكون من 6 أرقام.");
      return;
    }
    setIsSubmitting(true);
    try {
      const response = await verifyEmailWithOtp({ email: email.trim(), otp: trimmedOtp });
      const applied = await applyAuthResponse(response);
      setVerifyMode(false);
      setVerifyOtp("");
      setVerifyStatusMsg("");
      setFormNotice("");
      navigate(applied.role === "admin" ? "/dashboard" : "/profile", { replace: true });
    } catch (error) {
      setFormNotice(error?.message || "رمز التحقق غير صحيح أو منتهي الصلاحية.");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleResendVerification() {
    if (isSubmitting) return;
    setFormNotice("");
    setIsSubmitting(true);
    try {
      const response = await resendEmailVerification({ email: email.trim() });
      setVerifyStatusMsg(
        response?.message || "إذا كان البريد الإلكتروني مسجلاً وغير مفعّل، فقد تم إرسال رمز تحقق جديد."
      );
    } catch (error) {
      setFormNotice(error?.message || "تعذر إعادة إرسال الرمز. حاول مرة أخرى.");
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
          {verifyMode ? (
            <div className="space-y-5">
              <div className="flex items-center justify-between gap-2 border-b border-slate-100 pb-4 dark:border-slate-800">
                <div>
                  <h2 className="text-lg font-black text-slate-900 dark:text-white">
                    تأكيد البريد الإلكتروني
                  </h2>
                  <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                    أدخل رمز التحقق المكون من 6 أرقام المرسل إلى بريدك لتفعيل حسابك.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setVerifyMode(false);
                    setVerifyOtp("");
                    setFormNotice("");
                    setVerifyStatusMsg("");
                  }}
                  className="rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-bold text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
                >
                  العودة لتسجيل الدخول
                </button>
              </div>

              <form onSubmit={handleVerifyEmail} className="space-y-4">
                {verifyStatusMsg && (
                  <p role="status" className="rounded-xl bg-teal-50 px-3 py-2 text-xs font-bold text-teal-900 dark:bg-teal-950/50 dark:text-teal-200">
                    {verifyStatusMsg}
                  </p>
                )}
                {verifyStatusMsg && (
                  <p className="rounded-xl bg-slate-50 px-3 py-2 text-[11px] leading-relaxed text-slate-500 dark:bg-slate-800/60 dark:text-slate-400">
                    في حال عدم وصول الرسالة إلى البريد الوارد (Inbox) خلال دقيقة، يرجى مراجعة مجلد الرسائل غير المرغوب فيها (Spam) وتعليمها كرسالة آمنة.
                  </p>
                )}
                <div>
                  <label htmlFor="verify-otp" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                    رمز التحقق (6 أرقام)
                  </label>
                  <input
                    id="verify-otp"
                    className={`${inputClass} font-en text-center tracking-[0.4em] text-base font-bold`}
                    type="text"
                    inputMode="numeric"
                    dir="ltr"
                    maxLength={6}
                    placeholder="000000"
                    value={verifyOtp}
                    onChange={(e) => setVerifyOtp(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    required
                  />
                </div>

                {formNotice && (
                  <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-xs font-bold text-rose-800 dark:bg-rose-950/60 dark:text-rose-200">
                    {formNotice}
                  </p>
                )}

                <div className="flex flex-col gap-2 sm:flex-row">
                  <button
                    type="submit"
                    disabled={isSubmitting}
                    className="flex-1 rounded-2xl bg-[#0D9488] px-5 py-3 text-sm font-bold text-white shadow-sm transition-colors hover:bg-teal-700 disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer"
                  >
                    {isSubmitting ? "جاري التحقق..." : "تأكيد وتفعيل الحساب"}
                  </button>
                  <button
                    type="button"
                    disabled={isSubmitting}
                    onClick={handleResendVerification}
                    className="rounded-2xl border border-slate-200 px-4 py-3 text-xs font-bold text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
                  >
                    إعادة إرسال الرمز
                  </button>
                </div>
              </form>
            </div>
          ) : resetMode ? (
            <div className="space-y-5">
              <div className="flex items-center justify-between gap-2 border-b border-slate-100 pb-4 dark:border-slate-800">
                <div>
                  <h2 className="text-lg font-black text-slate-900 dark:text-white">
                    {resetMode === "request"
                      ? "استعادة كلمة المرور"
                      : "تعيين كلمة مرور جديدة"}
                  </h2>
                  <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                    {resetMode === "request"
                      ? "الخطوة 1 من 2: أدخل بريدك الإلكتروني لإرسال رمز تحقق مكون من 6 أرقام."
                      : "الخطوة 2 من 2: أدخل الرمز المرسل لبريدك وكلمة المرور الجديدة."}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setResetMode(null);
                    setFormNotice("");
                    setResetStatusMsg("");
                    setShowPassword(false);
                  }}
                  className="rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-bold text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
                >
                  العودة لتسجيل الدخول
                </button>
              </div>

              {resetMode === "request" ? (
                <form onSubmit={handleRequestResetOtp} className="space-y-4">
                  <div>
                    <label htmlFor="reset-email" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                      البريد الإلكتروني
                    </label>
                    <input
                      id="reset-email"
                      className={`${inputClass} font-en`}
                      type="email"
                      dir="ltr"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      autoComplete="email"
                      required
                      maxLength={254}
                    />
                  </div>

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
                    {isSubmitting ? "جاري إرسال الرمز..." : "إرسال رمز التحقق"}
                  </button>
                </form>
              ) : (
                <form onSubmit={handleConfirmResetPassword} className="space-y-4">
                  {resetStatusMsg && (
                    <p role="status" className="rounded-xl bg-teal-50 px-3 py-2 text-xs font-bold text-teal-900 dark:bg-teal-950/50 dark:text-teal-200">
                      {resetStatusMsg}
                    </p>
                  )}
                  {resetStatusMsg && (
                    <p className="rounded-xl bg-slate-50 px-3 py-2 text-[11px] leading-relaxed text-slate-500 dark:bg-slate-800/60 dark:text-slate-400">
                      في حال عدم وصول الرسالة إلى البريد الوارد (Inbox) خلال دقيقة، يرجى مراجعة مجلد الرسائل غير المرغوب فيها (Spam) وتعليمها كرسالة آمنة.
                    </p>
                  )}
                  <div>
                    <label htmlFor="reset-otp" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                      رمز التحقق (6 أرقام)
                    </label>
                    <input
                      id="reset-otp"
                      className={`${inputClass} font-en text-center tracking-[0.4em] text-base font-bold`}
                      type="text"
                      inputMode="numeric"
                      dir="ltr"
                      maxLength={6}
                      placeholder="000000"
                      value={resetOtp}
                      onChange={(e) => setResetOtp(e.target.value.replace(/\D/g, "").slice(0, 6))}
                      required
                    />
                  </div>
                  <div>
                    <label htmlFor="reset-new-password" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                      كلمة المرور الجديدة (8 أحرف على الأقل)
                    </label>
                    <div className="relative">
                      <input
                        id="reset-new-password"
                        className={`${inputClass} pr-12 font-en`}
                        type={showPassword ? "text" : "password"}
                        dir="ltr"
                        value={resetNewPassword}
                        onChange={(e) => setResetNewPassword(e.target.value)}
                        autoComplete="new-password"
                        required
                        minLength={8}
                      />
                      <button
                        type="button"
                        onClick={() => setShowPassword((visible) => !visible)}
                        aria-label={showPassword ? "إخفاء كلمة المرور" : "إظهار كلمة المرور"}
                        className="absolute inset-y-0 right-3 flex items-center text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white cursor-pointer"
                      >
                        <svg xmlns="http://www.w3.org/2000/svg" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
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

                  {formNotice && (
                    <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-xs font-bold text-rose-800 dark:bg-rose-950/60 dark:text-rose-200">
                      {formNotice}
                    </p>
                  )}

                  <div className="flex flex-col gap-2 sm:flex-row">
                    <button
                      type="submit"
                      disabled={isSubmitting}
                      className="flex-1 rounded-2xl bg-[#0D9488] px-5 py-3 text-sm font-bold text-white shadow-sm transition-colors hover:bg-teal-700 disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer"
                    >
                      {isSubmitting ? "جاري التحديث..." : "تأكيد وتحديث كلمة المرور"}
                    </button>
                    <button
                      type="button"
                      disabled={isSubmitting}
                      onClick={() => {
                        setFormNotice("");
                        setResetMode("request");
                      }}
                      className="rounded-2xl border border-slate-200 px-4 py-3 text-xs font-bold text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      إعادة إرسال الرمز
                    </button>
                  </div>
                </form>
              )}
            </div>
          ) : (
          <>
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
                  setResetSuccessMsg("");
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
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <label htmlFor="auth-password" className="block text-xs font-bold text-slate-700 dark:text-slate-300">كلمة المرور</label>
                {activeTab === "login" && (
                  <button
                    type="button"
                    onClick={() => {
                      setResetMode("request");
                      setFormNotice("");
                      setResetSuccessMsg("");
                      setResetStatusMsg("");
                      setShowPassword(false);
                    }}
                    className="text-xs font-bold text-[#0D9488] hover:underline dark:text-teal-400 cursor-pointer"
                  >
                    نسيت كلمة المرور؟
                  </button>
                )}
              </div>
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

            {resetSuccessMsg && (
              <p role="status" className="rounded-xl bg-emerald-50 px-3 py-2 text-xs font-bold text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200">
                {resetSuccessMsg}
              </p>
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
          </>
          )}
        </section>
      </div>
    </main>
  );
}
