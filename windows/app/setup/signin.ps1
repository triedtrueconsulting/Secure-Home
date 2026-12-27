# Lets Windows sign the owner in by itself when the PC starts, or stops that again.
# -Turn is on, off, or remove, which only undoes what this script itself turned on.
# Started without administrator rights, it asks for them and runs itself once more.
# The password is typed into Windows' own window. It is kept where Windows keeps such
# secrets, never in a file, and the app doesn't see it.
# Exit codes: 0 done, 1223 the owner said no, 20 wrong password, 21 it did not work.
param([string]$Turn, [string]$User)
$ErrorActionPreference = 'Stop'

if (-not $User) {
  $User = [Security.Principal.WindowsIdentity]::GetCurrent().Name
  $words = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Turn $Turn -User `"$User`""
  try {
    $process = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList $words
  } catch {
    exit 1223
  }
  exit $process.ExitCode
}

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class SignIn {
  [StructLayout(LayoutKind.Sequential)]
  struct Text { public ushort Length; public ushort Room; public IntPtr Letters; }

  [StructLayout(LayoutKind.Sequential)]
  struct Nothing { public int Length; public IntPtr A; public IntPtr B; public uint C; public IntPtr D; public IntPtr E; }

  [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool LogonUserW(string user, string domain, string password, int type, int provider, out IntPtr token);
  [DllImport("kernel32.dll")]
  static extern bool CloseHandle(IntPtr handle);
  [DllImport("advapi32.dll")]
  static extern uint LsaOpenPolicy(IntPtr system, ref Nothing nothing, uint access, out IntPtr policy);
  [DllImport("advapi32.dll")]
  static extern uint LsaStorePrivateData(IntPtr policy, ref Text name, IntPtr data);
  [DllImport("advapi32.dll")]
  static extern uint LsaClose(IntPtr policy);
  [DllImport("advapi32.dll")]
  static extern int LsaNtStatusToWinError(uint status);

  public static bool Works(string user, string domain, string password) {
    IntPtr token;
    if (!LogonUserW(user, domain, password, 2, 0, out token)) return false;
    CloseHandle(token);
    return true;
  }

  static Text Make(string text) {
    Text made = new Text();
    made.Letters = Marshal.StringToHGlobalUni(text);
    made.Length = (ushort)(text.Length * 2);
    made.Room = (ushort)(text.Length * 2 + 2);
    return made;
  }

  // Without a password, the one that was kept is deleted.
  public static int Keep(string password) {
    IntPtr policy;
    Nothing nothing = new Nothing();
    uint status = LsaOpenPolicy(IntPtr.Zero, ref nothing, 0x20, out policy); // create a secret
    if (status != 0) return LsaNtStatusToWinError(status);
    Text name = Make("DefaultPassword");
    IntPtr data = IntPtr.Zero;
    Text secret = new Text();
    try {
      if (password != null) {
        secret = Make(password);
        data = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(Text)));
        Marshal.StructureToPtr(secret, data, false);
      }
      return LsaNtStatusToWinError(LsaStorePrivateData(policy, ref name, data));
    } finally {
      if (password != null) Marshal.ZeroFreeGlobalAllocUnicode(secret.Letters);
      Marshal.FreeHGlobal(data);
      Marshal.FreeHGlobal(name.Letters);
      LsaClose(policy);
    }
  }
}
'@

$winlogon = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
# Tells the app that this was its doing, so that it locks the screen
$own = 'HKLM:\SOFTWARE\Secure Home'
$NOT_THERE = 2

function Stop-SignIn {
  Set-ItemProperty $winlogon AutoAdminLogon '0'
  Remove-ItemProperty $winlogon DefaultPassword -ErrorAction SilentlyContinue
  $code = [SignIn]::Keep($null)
  Remove-Item $own -Recurse -ErrorAction SilentlyContinue
  $code
}

try {
  if ($Turn -eq 'remove' -and -not (Test-Path $own)) { exit 0 }
  if ($Turn -ne 'on') {
    $code = Stop-SignIn
    if ($code -ne 0 -and $code -ne $NOT_THERE) { exit 21 }
    exit 0
  }
  $domain, $name = $User -split '\\', 2
  $typed = $Host.UI.PromptForCredential('Secure Home', "Type the password you use to sign in to Windows, not the PIN.", $User, '')
  if (-not $typed) { exit 1223 }
  $password = $typed.GetNetworkCredential().Password
  # A wrong one would leave the PC at the sign-in screen after the next power cut.
  if (-not [SignIn]::Works($name, $domain, $password)) { exit 20 }
  if ([SignIn]::Keep($password) -ne 0) { exit 21 }
  Remove-ItemProperty $winlogon DefaultPassword, AutoLogonCount -ErrorAction SilentlyContinue
  Set-ItemProperty $winlogon DefaultUserName $name
  Set-ItemProperty $winlogon DefaultDomainName $domain
  # Before the last step, so that the desktop is never left open without this
  New-Item $own -Force | Out-Null
  Set-ItemProperty $winlogon AutoAdminLogon '1'
} catch {
  exit 21
}
exit 0
