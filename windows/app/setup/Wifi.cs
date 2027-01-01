// The PC's Wi-Fi through Windows' own interface, for the first setup of a camera.
// Windows PowerShell compiles this with C# 5, so newer words of the language don't work.
// https://learn.microsoft.com/windows/win32/api/wlanapi/

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security;
using System.Text;
using System.Threading;

namespace SecureHome
{
    /// <summary>It can't go on. The code says why, and wifi.js has the words for it.</summary>
    public class WifiException : Exception
    {
        public WifiException(string code) : base(code) { }
    }

    public class Adapter
    {
        public Guid Id;
        public string Name;
        public bool Connected;
        public string Profile;
        public string Ssid;
        public string Bssid;
    }

    public class Network
    {
        public string Name;
        public string Bssid;
        public int Signal;
        public bool Open;
    }

    public class Place
    {
        public string Address;
        public string Camera;
    }

    public class Wifi : IDisposable
    {
        const int SCAN_MS = 4000; // Windows gives drivers this long
        const int JOIN_MS = 45000;
        const int POLL_MS = 500;
        const int TRIES = 3;
        const uint NOT_RUNNING = 1062, NO_SERVICE = 1060, DENIED = 5, RADIO_OFF = 0x80342002;
        const int CONNECTED = 1, NOT_READY = 0;
        const int CURRENT_CONNECTION = 7;
        const int SAVED = 0, TEMPORARY = 1; // kinds of profile to connect with
        const int INFRASTRUCTURE = 1, ANY = 3;
        const int PRIVACY = 0x10;
        const byte RSN = 48, VENDOR = 221;

        [StructLayout(LayoutKind.Sequential)]
        public struct Ssid
        {
            public uint Length;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 32)] public byte[] Bytes;
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct InterfaceInfo
        {
            public Guid Id;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string Description;
            public int State;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct Bss
        {
            public Ssid Ssid;
            public uint PhyId;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 6)] public byte[] Bssid;
            public int BssType;
            public int PhyType;
            public int Rssi;
            public uint LinkQuality;
            [MarshalAs(UnmanagedType.U1)] public bool InRegDomain;
            public ushort BeaconPeriod;
            public ulong Timestamp;
            public ulong HostTimestamp;
            public ushort Capability;
            public uint Frequency;
            public uint RateCount;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 126)] public ushort[] Rates;
            public uint IeOffset;
            public uint IeSize;
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct Connection
        {
            public int State;
            public int Mode;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string Profile;
            public Ssid Ssid;
            public int BssType;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 6)] public byte[] Bssid;
            public int PhyType;
            public uint PhyIndex;
            public uint Quality;
            public uint ReceiveRate;
            public uint SendRate;
            public int SecurityEnabled;
            public int OneXEnabled;
            public int Authentication;
            public int Cipher;
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct ConnectionParameters
        {
            public int Mode;
            [MarshalAs(UnmanagedType.LPWStr)] public string Profile;
            public IntPtr Ssid;
            public IntPtr Bssids;
            public int BssType;
            public uint Flags;
        }

        [DllImport("wlanapi.dll")]
        static extern uint WlanOpenHandle(uint version, IntPtr reserved, out uint negotiated, out IntPtr handle);
        [DllImport("wlanapi.dll")]
        static extern uint WlanCloseHandle(IntPtr handle, IntPtr reserved);
        [DllImport("wlanapi.dll")]
        static extern uint WlanEnumInterfaces(IntPtr handle, IntPtr reserved, out IntPtr list);
        [DllImport("wlanapi.dll")]
        static extern uint WlanScan(IntPtr handle, ref Guid id, IntPtr ssid, IntPtr ieData, IntPtr reserved);
        [DllImport("wlanapi.dll")]
        static extern uint WlanGetNetworkBssList(IntPtr handle, ref Guid id, IntPtr ssid, int bssType, bool security, IntPtr reserved, out IntPtr list);
        [DllImport("wlanapi.dll")]
        static extern uint WlanQueryInterface(IntPtr handle, ref Guid id, int code, IntPtr reserved, out uint size, out IntPtr data, IntPtr valueType);
        [DllImport("wlanapi.dll")]
        static extern uint WlanConnect(IntPtr handle, ref Guid id, ref ConnectionParameters parameters, IntPtr reserved);
        [DllImport("wlanapi.dll")]
        static extern uint WlanDisconnect(IntPtr handle, ref Guid id, IntPtr reserved);
        [DllImport("wlanapi.dll")]
        static extern void WlanFreeMemory(IntPtr memory);

        readonly IntPtr handle;

        public Wifi()
        {
            uint negotiated;
            // Windows does not run its Wi-Fi service on a PC that has none.
            Check(WlanOpenHandle(2, IntPtr.Zero, out negotiated, out handle));
        }

        public void Dispose()
        {
            WlanCloseHandle(handle, IntPtr.Zero);
        }

        static void Check(uint code)
        {
            if (code == 0) return;
            if (code == NOT_RUNNING || code == NO_SERVICE) throw new WifiException("no-adapter");
            if (code == DENIED) throw new WifiException("denied");
            if (code == RADIO_OFF) throw new WifiException("off");
            throw new WifiException("windows-" + code);
        }

        static string Text(Ssid ssid)
        {
            return Encoding.UTF8.GetString(ssid.Bytes, 0, (int)Math.Min(ssid.Length, 32)).Trim('\0');
        }

        static string Hardware(byte[] address)
        {
            return BitConverter.ToString(address).Replace('-', ':').ToLowerInvariant();
        }

        /// <summary>One that is not in use comes first, so that nothing is interrupted.</summary>
        public Adapter Find()
        {
            IntPtr list;
            Check(WlanEnumInterfaces(handle, IntPtr.Zero, out list));
            var found = new List<Adapter>();
            try
            {
                int count = Marshal.ReadInt32(list);
                int size = Marshal.SizeOf(typeof(InterfaceInfo));
                for (int i = 0; i < count; i++)
                {
                    var info = (InterfaceInfo)Marshal.PtrToStructure(new IntPtr(list.ToInt64() + 8 + i * size), typeof(InterfaceInfo));
                    if (info.State != NOT_READY) found.Add(Look(info.Id, info.Description));
                }
            }
            finally
            {
                WlanFreeMemory(list);
            }
            if (found.Count == 0) throw new WifiException("no-adapter");
            var free = found.Find(delegate(Adapter one) { return !one.Connected; });
            return free ?? found[0];
        }

        /// <summary>What an adapter is connected to now.</summary>
        public Adapter Look(Guid id, string name)
        {
            var adapter = new Adapter { Id = id, Name = name };
            uint size;
            IntPtr data;
            uint code = WlanQueryInterface(handle, ref id, CURRENT_CONNECTION, IntPtr.Zero, out size, out data, IntPtr.Zero);
            if (code == DENIED) Check(code);
            if (code != 0) return adapter; // not connected
            try
            {
                var now = (Connection)Marshal.PtrToStructure(data, typeof(Connection));
                adapter.Connected = now.State == CONNECTED;
                // Windows has another number for a network that it joined by itself.
                adapter.Profile = now.Mode == TEMPORARY ? null : now.Profile;
                adapter.Ssid = Text(now.Ssid);
                adapter.Bssid = Hardware(now.Bssid);
            }
            finally
            {
                WlanFreeMemory(data);
            }
            return adapter;
        }

        /// <summary>The 2.4 GHz networks in range. A hidden one only answers to its name.</summary>
        public List<Network> Scan(Guid id, string ssid, int times)
        {
            var found = new Dictionary<string, Network>();
            IntPtr wanted = IntPtr.Zero;
            try
            {
                if (ssid != null) wanted = Native(ssid);
                bool worked = false;
                uint code = 0;
                for (int i = 0; i < times; i++)
                {
                    code = WlanScan(handle, ref id, wanted, IntPtr.Zero, IntPtr.Zero);
                    worked |= code == 0;
                    Thread.Sleep(SCAN_MS);
                    foreach (var one in Heard(id, IntPtr.Zero)) found[one.Bssid] = one;
                    if (ssid == null) continue;
                    foreach (var one in Heard(id, wanted))
                    {
                        one.Name = ssid;
                        found[one.Bssid] = one;
                    }
                }
                if (!worked) Check(code);
            }
            finally
            {
                Marshal.FreeHGlobal(wanted);
            }
            return new List<Network>(found.Values);
        }

        static IntPtr Native(string text)
        {
            var bytes = Encoding.UTF8.GetBytes(text);
            if (bytes.Length > 32) throw new WifiException("name");
            var ssid = new Ssid { Length = (uint)bytes.Length, Bytes = new byte[32] };
            bytes.CopyTo(ssid.Bytes, 0);
            var memory = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(Ssid)));
            Marshal.StructureToPtr(ssid, memory, false);
            return memory;
        }

        List<Network> Heard(Guid id, IntPtr wanted)
        {
            var found = new List<Network>();
            var now = Look(id, null);
            IntPtr list;
            Check(WlanGetNetworkBssList(handle, ref id, wanted, wanted == IntPtr.Zero ? ANY : INFRASTRUCTURE, true, IntPtr.Zero, out list));
            try
            {
                int count = Marshal.ReadInt32(list, 4);
                int size = Marshal.SizeOf(typeof(Bss));
                for (int i = 0; i < count; i++)
                {
                    var entry = new IntPtr(list.ToInt64() + 8 + i * size);
                    var bss = (Bss)Marshal.PtrToStructure(entry, typeof(Bss));
                    if (bss.Frequency < 2400000 || bss.Frequency > 2500000 || bss.BssType != INFRASTRUCTURE) continue;
                    var more = new byte[bss.IeSize];
                    Marshal.Copy(new IntPtr(entry.ToInt64() + bss.IeOffset), more, 0, more.Length);
                    var bssid = Hardware(bss.Bssid);
                    var name = Text(bss.Ssid);
                    found.Add(new Network
                    {
                        // The PC's own network may be hidden too.
                        Name = name == "" && bssid == now.Bssid ? now.Ssid : name,
                        Bssid = bssid,
                        Signal = bss.Rssi,
                        Open = (bss.Capability & PRIVACY) == 0 && !Locked(more),
                    });
                }
            }
            finally
            {
                WlanFreeMemory(list);
            }
            return found;
        }

        /// <summary>Whether what a network says about itself names WPA in any version.</summary>
        static bool Locked(byte[] parts)
        {
            for (int at = 0; at + 1 < parts.Length; at += 2 + parts[at + 1])
            {
                if (parts[at] == RSN) return true;
                if (parts[at] == VENDOR && at + 5 < parts.Length && parts[at + 2] == 0 && parts[at + 3] == 0x50 && parts[at + 4] == 0xf2 && parts[at + 5] == 1) return true;
            }
            return false;
        }

        /// <summary>Join an open network for now. Windows does not remember it.</summary>
        public Place Join(Guid id, string ssid, string bssid)
        {
            var hex = BitConverter.ToString(Encoding.UTF8.GetBytes(ssid)).Replace("-", "");
            var profile = "<?xml version=\"1.0\"?><WLANProfile xmlns=\"http://www.microsoft.com/networking/WLAN/profile/v1\">"
                + "<name>" + SecurityElement.Escape(ssid) + "</name>"
                + "<SSIDConfig><SSID><hex>" + hex + "</hex></SSID></SSIDConfig>"
                + "<connectionType>ESS</connectionType><connectionMode>manual</connectionMode>"
                + "<MSM><security><authEncryption><authentication>open</authentication><encryption>none</encryption><useOneX>false</useOneX></authEncryption></security></MSM>"
                + "</WLANProfile>";
            Adapter now = null;
            for (int i = 0; i < TRIES && now == null; i++)
            {
                Connect(id, TEMPORARY, profile);
                now = Wait(id, delegate(Adapter one) { return one.Ssid == ssid; }, JOIN_MS / TRIES);
            }
            if (now == null) throw new WifiException("join");
            // Another transmitter with the same name could be anybody's.
            if (now.Bssid != bssid) throw new WifiException("other");
            return Find(id);
        }

        void Connect(Guid id, int mode, string profile)
        {
            var parameters = new ConnectionParameters { Mode = mode, Profile = profile, BssType = INFRASTRUCTURE };
            Check(WlanConnect(handle, ref id, ref parameters, IntPtr.Zero));
        }

        Adapter Wait(Guid id, Predicate<Adapter> right, int milliseconds)
        {
            var clock = Stopwatch.StartNew();
            while (clock.ElapsedMilliseconds < milliseconds)
            {
                Thread.Sleep(POLL_MS);
                var now = Look(id, null);
                if (now.Connected && right(now)) return now;
            }
            return null;
        }

        /// <summary>This PC's address in the camera's little network, and the camera's.</summary>
        static Place Find(Guid id)
        {
            var clock = Stopwatch.StartNew();
            while (clock.ElapsedMilliseconds < JOIN_MS)
            {
                foreach (var card in NetworkInterface.GetAllNetworkInterfaces())
                {
                    Guid one;
                    if (!Guid.TryParse(card.Id, out one) || one != id) continue;
                    foreach (var own in card.GetIPProperties().UnicastAddresses)
                    {
                        if (own.Address.AddressFamily != AddressFamily.InterNetwork) continue;
                        var address = own.Address.GetAddressBytes();
                        if (address[0] == 169 && address[1] == 254) continue; // none was given yet
                        return new Place { Address = own.Address.ToString(), Camera = First(address, own.IPv4Mask.GetAddressBytes()) };
                    }
                }
                Thread.Sleep(POLL_MS);
            }
            throw new WifiException("address");
        }

        /// <summary>The camera is the router of its network, with the first address there.</summary>
        public static string First(byte[] address, byte[] mask)
        {
            var first = new byte[4];
            for (int i = 0; i < 4; i++) first[i] = (byte)(address[i] & mask[i]);
            first[3] += 1;
            return string.Join(".", first);
        }

        /// <summary>Back to the network from before, or off the camera's if there was none.</summary>
        public void Leave(Guid id, string profile)
        {
            if (string.IsNullOrEmpty(profile))
            {
                if (Look(id, null).Connected) Check(WlanDisconnect(handle, ref id, IntPtr.Zero));
                return;
            }
            Predicate<Adapter> back = delegate(Adapter one) { return one.Profile == profile; };
            for (int i = 0; i < TRIES; i++)
            {
                // Windows may have gone back by itself, once the camera's network was gone.
                var now = Look(id, null);
                if (now.Connected && back(now)) return;
                Connect(id, SAVED, profile);
                if (Wait(id, back, JOIN_MS / TRIES) != null) return;
            }
            throw new WifiException("back");
        }
    }
}
