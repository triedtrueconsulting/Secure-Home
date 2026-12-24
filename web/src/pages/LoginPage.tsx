import { UserAuthForm } from "@/components/auth/AuthForm";
import Logo from "@/components/Logo";
import { ThemeProvider } from "@/context/theme-provider";
import "@/utils/i18n";
import { LanguageProvider } from "@/context/language-provider";

function LoginPage() {
  return (
    <ThemeProvider defaultTheme="system" storageKey="frigate-ui-theme">
      <LanguageProvider>
        <div className="h-dvh w-full overflow-auto">
          <div className="flex min-h-full flex-col items-center justify-center gap-8 p-8">
            <div className="flex items-center gap-4">
              <Logo className="size-12" />
              <h1 className="text-3xl font-medium text-primary">Secure Home</h1>
            </div>
            <div className="w-full max-w-[400px]">
              <UserAuthForm />
            </div>
          </div>
        </div>
      </LanguageProvider>
    </ThemeProvider>
  );
}

export default LoginPage;
