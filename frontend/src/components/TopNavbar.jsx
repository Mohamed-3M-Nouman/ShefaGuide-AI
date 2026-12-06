import { NavLink, Link, useNavigate } from "react-router";
import { useApp } from "../context/appContext";
import BrandLogo from "./BrandLogo";

function getNavLinkClass({ isActive }) {
  const base =
    "inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs sm:text-sm font-semibold transition-all whitespace-nowrap";
  return `${base} ${
    isActive
      ? "bg-[#0D9488] text-white shadow-xs"
      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white"
  }`;
}

export default function TopNavbar() {
  const navigate = useNavigate();
  const { theme, toggleTheme, savedPasses, authUser, authStatus, logout } = useApp();
  const isAdmin = authUser?.role === "admin";
  const isAuthenticated = authStatus === "authenticated";

  function handleLogout() {
    logout();
    navigate("/", { replace: true });
  }

  return (
    <header className="shrink-0 border-b border-slate-200 bg-white/95 backdrop-blur-sm dark:border-slate-800 dark:bg-slate-900/95 print:hidden">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-2.5">
        <Link to={isAdmin ? "/dashboard" : "/"} className="group flex items-center gap-2.5">
          <BrandLogo className="h-10 w-10 shrink-0 drop-shadow-xs transition-transform group-hover:scale-105" />
          <div className="leading-tight">
            <div className="flex items-center gap-2">
              <span className="text-base font-extrabold text-slate-900 dark:text-white">شفاء جايد</span>
              <span className="font-en hidden rounded-md bg-teal-50 px-1.5 py-0.5 text-[11px] font-semibold text-[#0D9488] dark:bg-teal-950/60 dark:text-teal-300 sm:inline-block">
                ShefaGuide AI
              </span>
            </div>
            <p className="text-[11px] text-slate-500 dark:text-slate-400">
              {isAdmin ? "لوحة إدارة النظام" : "منصة الفرز الطبي الذكي الآمن"}
            </p>
          </div>
        </Link>

        <nav aria-label="التنقل الرئيسي" className="flex flex-wrap items-center gap-1">
          {isAdmin ? (
            <NavLink to="/dashboard" className={getNavLinkClass}>لوحة الإدارة</NavLink>
          ) : (
            <>
              <NavLink to="/" end className={getNavLinkClass}>الرئيسية</NavLink>
              <NavLink to="/triage" className={getNavLinkClass}>التقييم الذكي</NavLink>
              <NavLink to="/profile" className={getNavLinkClass}>الملف الطبي</NavLink>
              <NavLink to="/history" className={getNavLinkClass}>
                <span>أرشيف البطاقات</span>
                {savedPasses.length > 0 && (
                  <span className="font-en rounded-full bg-indigo-100 px-1.5 py-0.5 text-[10px] font-bold text-[#4F46E5] dark:bg-indigo-950 dark:text-indigo-300">
                    {savedPasses.length}
                  </span>
                )}
              </NavLink>
            </>
          )}
        </nav>

        <div className="flex items-center gap-2">
          <span className="hidden rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-bold text-emerald-800 dark:border-emerald-800/60 dark:bg-emerald-950/50 dark:text-emerald-300 md:inline-flex">
            🔒 {isAuthenticated ? "حساب موثّق" : "وضع الزائر"}
          </span>
          {isAuthenticated ? (
            <button
              type="button"
              onClick={handleLogout}
              className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-700 transition-colors hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
            >
              تسجيل الخروج
            </button>
          ) : (
            <NavLink to="/auth" className={getNavLinkClass}>تسجيل الدخول</NavLink>
          )}
          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === "dark" ? "التبديل إلى الوضع النهاري" : "التبديل إلى الوضع الليلي"}
            title={theme === "dark" ? "التبديل إلى الوضع النهاري" : "التبديل إلى الوضع الليلي"}
            className="flex h-9 w-9 items-center justify-center rounded-xl border border-slate-200 bg-slate-50 text-base text-slate-700 transition-colors hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-amber-300 dark:hover:bg-slate-700"
          >
            {theme === "dark" ? "☀️" : "🌙"}
          </button>
        </div>
      </div>
    </header>
  );
}
