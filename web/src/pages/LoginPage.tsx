import { UserAuthForm } from "@/components/auth/AuthForm";
import logo from "@/assets/logo-stacked.svg";
import scene from "@/assets/scene.jpg";
import { ThemeProvider } from "@/context/theme-provider";
import "@/utils/i18n";
import { LanguageProvider } from "@/context/language-provider";

function LoginPage() {
  return (
    <ThemeProvider defaultTheme="system" storageKey="frigate-ui-theme">
      <LanguageProvider>
        <div className="relative size-full overflow-auto bg-black">
          <img
            src={scene}
            alt=""
            className="fixed inset-0 size-full object-cover object-[60%_100%]"
          />
          <div className="relative flex min-h-full flex-col items-center justify-center gap-8 p-8">
            <img src={logo} alt="Secure Home" className="w-72" />
            <div className="w-full max-w-[400px] rounded-xl bg-background p-6">
              <UserAuthForm />
            </div>
          </div>
        </div>
      </LanguageProvider>
    </ThemeProvider>
  );
}

export default LoginPage;
