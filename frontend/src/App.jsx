import { BrowserRouter, Route, Routes, Link, Navigate, useLocation } from "react-router";

import AppProvider from "./context/AppProvider";
import { useApp } from "./context/appContext";
import MedicalDisclaimer from "./components/MedicalDisclaimer";
import TopNavbar from "./components/TopNavbar";
import DoctorPassModal from "./components/DoctorPassModal";
import ChatInterface from "./components/ChatInterface";
import LandingPage from "./pages/LandingPage";
import AuthPage from "./pages/AuthPage";
import ProfileVaultPage from "./pages/ProfileVaultPage";
import HistoryArchivePage from "./pages/HistoryArchivePage";
import Dashboard from "./pages/Dashboard";

function RouteAccess({ children, roles }) {
  const { authStatus, authUser } = useApp();
  const location = useLocation();

  if (authStatus === "loading") {
    return (
      <main className="flex flex-1 items-center justify-center p-8" aria-live="polite">
        <p className="text-sm font-semibold text-slate-600 dark:text-slate-300">
          جارٍ التحقق من صلاحيات الوصول...
        </p>
      </main>
    );
  }

  const role = authUser?.role || "guest";
  if (!roles.includes(role)) {
    const destination = role === "admin" ? "/dashboard" : role === "patient" ? "/triage" : "/";
    return <Navigate to={destination} replace state={{ from: location.pathname }} />;
  }
  return children;
}

function LandingRoute() {
  const { authStatus, authUser } = useApp();
  if (authStatus === "loading") return null;
  if (authUser?.role === "admin") return <Navigate to="/dashboard" replace />;
  return <LandingPage />;
}

function AuthRoute() {
  return <AuthPage />;
}

function AppRoutes() {
  const { authStatus, workspaceSyncError } = useApp();

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-[#F8FAFC] text-slate-900 dark:bg-[#0F172A] dark:text-slate-100 print:h-auto print:overflow-visible print:bg-white">
      <MedicalDisclaimer />
      {authStatus !== "loading" && <TopNavbar />}
      {authStatus === "unavailable" && workspaceSyncError && (
        <p
          role="alert"
          className="shrink-0 border-b border-amber-300 bg-amber-50 px-4 py-2 text-center text-xs font-semibold text-amber-900 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-200"
        >
          تعذر استعادة بيانات الحساب من الخادم. لم يتم حذف بيانات الحساب؛ أعد تحميل الصفحة بعد عودة الاتصال.
        </p>
      )}
      <Routes>
        <Route path="/" element={<LandingRoute />} />
        <Route path="/auth" element={<AuthRoute />} />
        <Route path="/profile" element={<RouteAccess roles={["patient", "guest"]}><ProfileVaultPage /></RouteAccess>} />
        <Route path="/triage" element={<RouteAccess roles={["patient", "guest"]}><ChatInterface /></RouteAccess>} />
        <Route path="/history" element={<RouteAccess roles={["patient", "guest"]}><HistoryArchivePage /></RouteAccess>} />
        <Route path="/dashboard" element={<RouteAccess roles={["admin"]}><Dashboard /></RouteAccess>} />
        <Route
          path="*"
          element={
            <main className="flex flex-1 flex-col items-center justify-center p-8 text-center">
              <h1 className="text-2xl font-black">الصفحة غير موجودة</h1>
              <p className="mt-2 text-sm text-slate-500 dark:text-slate-400">
                يمكنك الرجوع إلى الصفحة الرئيسية أو بدء الفرز الطبي مباشرة.
              </p>
              <Link to="/" className="mt-4 rounded-xl bg-[#0D9488] px-5 py-2.5 text-sm font-bold text-white">
                العودة للرئيسية
              </Link>
            </main>
          }
        />
      </Routes>
      <DoctorPassModal />
    </div>
  );
}

export default function App() {
  return (
    <AppProvider>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </AppProvider>
  );
}
