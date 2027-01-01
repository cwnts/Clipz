// Self-contained Windows Core Audio (WASAPI) loopback & microphone capture helper for Clipz.
// Compiles with Windows' built-in .NET Framework csc.exe (zero external SDKs, drivers, Stereo Mix, or VB-Cable):
//   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /optimize+ /out:clipz-win-audio.exe clipz_win_audio.cs
//
// Commands:
//   clipz-win-audio status                   -> JSON {"loopback":true,"speaker":"...","microphone":"..."}
//   clipz-win-audio loopback [--rate 48000]  -> 16-bit stereo PCM (s16le) of default speaker output on stdout
//   clipz-win-audio mic [--rate 16000] [--channels 1] -> 16-bit PCM of default microphone on stdout
//
// Exits cleanly when stdin closes or stdout pipe breaks, so it never outlives Clipz.

using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace ClipzWinAudio
{
    internal enum EDataFlow { eRender = 0, eCapture = 1, eAll = 2 }
    internal enum ERole { eConsole = 0, eMultimedia = 1, eCommunications = 2 }
    internal enum AUDCLNT_SHAREMODE { SHARED = 0, EXCLUSIVE = 1 }

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    internal struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct PROPERTYKEY
    {
        public Guid fmtid;
        public uint pid;
    }

    [StructLayout(LayoutKind.Explicit)]
    internal struct PROPVARIANT
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr pwszVal;
    }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    internal class MMDeviceEnumeratorComObject { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(EDataFlow dataFlow, uint dwStateMask, out IntPtr ppDevices);
        int GetDefaultAudioEndpoint(EDataFlow dataFlow, ERole role, out IMMDevice ppEndpoint);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDevice
    {
        int Activate(ref Guid iid, uint dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
        int OpenPropertyStore(uint stgmAccess, out IPropertyStore ppProperties);
        int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
        int GetState(out uint pdwState);
    }

    [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IPropertyStore
    {
        int GetCount(out uint cProps);
        int GetAt(uint iProp, out PROPERTYKEY pkey);
        int GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        int Initialize(AUDCLNT_SHAREMODE ShareMode, uint StreamFlags, long hnsBufferDuration, long hnsPeriodicity, ref WAVEFORMATEX pFormat, IntPtr AudioSessionGuid);
        int GetBufferSize(out uint pNumBufferFrames);
        int GetStreamLatency(out long phnsLatency);
        int GetCurrentPadding(out uint pNumPaddingFrames);
        int IsFormatSupported(AUDCLNT_SHAREMODE ShareMode, ref WAVEFORMATEX pFormat, IntPtr ppClosestMatch);
        int GetMixFormat(out IntPtr ppDeviceFormat);
        int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        int Start();
        int Stop();
        int Reset();
        int SetEventHandle(IntPtr eventHandle);
        int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        int ReleaseBuffer(uint NumFramesRead);
        int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    internal static class Program
    {
        private const uint CLSCTX_ALL = 23;
        private const uint STGM_READ = 0;
        private const uint AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
        private const uint AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000;
        private const uint AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000;
        private const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x2;

        [DllImport("ole32.dll")]
        private static extern int PropVariantClear(ref PROPVARIANT pvar);

        private static volatile bool _stopping = false;

        private static string FriendlyName(IMMDevice device)
        {
            if (device == null) return "";
            try
            {
                IPropertyStore store;
                if (device.OpenPropertyStore(STGM_READ, out store) != 0 || store == null) return "Default device";
                PROPERTYKEY key = new PROPERTYKEY
                {
                    fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"),
                    pid = 14
                };
                PROPVARIANT pv;
                if (store.GetValue(ref key, out pv) == 0 && pv.vt == 31 && pv.pwszVal != IntPtr.Zero)
                {
                    string name = Marshal.PtrToStringUni(pv.pwszVal) ?? "";
                    PropVariantClear(ref pv);
                    return name;
                }
            }
            catch { }
            return "Default device";
        }

        private static string JsonEscape(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "").Replace("\n", " ");
        }

        private static IMMDevice TryGetDefault(IMMDeviceEnumerator enumerator, EDataFlow flow)
        {
            try
            {
                IMMDevice dev;
                int hr = enumerator.GetDefaultAudioEndpoint(flow, ERole.eConsole, out dev);
                return hr == 0 ? dev : null;
            }
            catch { return null; }
        }

        private static int PrintStatus()
        {
            var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
            IMMDevice speaker = TryGetDefault(enumerator, EDataFlow.eRender);
            IMMDevice mic = TryGetDefault(enumerator, EDataFlow.eCapture);
            string spkName = FriendlyName(speaker);
            string micName = FriendlyName(mic);
            string ok = speaker != null ? "true" : "false";
            Console.Out.WriteLine(
                "{\"loopback\":" + ok + ",\"speaker\":\"" + JsonEscape(spkName) + "\",\"microphone\":\"" + JsonEscape(micName) + "\"}"
            );
            return speaker != null ? 0 : 1;
        }

        private static void WatchStdin()
        {
            try
            {
                Stream stdin = Console.OpenStandardInput();
                byte[] buf = new byte[64];
                while (stdin.Read(buf, 0, buf.Length) > 0) { }
            }
            catch { }
            _stopping = true;
        }

        private static int StreamAudio(bool loopback, uint rate, ushort channels)
        {
            var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
            IMMDevice device = TryGetDefault(enumerator, loopback ? EDataFlow.eRender : EDataFlow.eCapture);
            if (device == null)
            {
                Console.Error.WriteLine("clipz-win-audio: no audio endpoint available");
                return 1;
            }

            Guid iidAudioClient = typeof(IAudioClient).GUID;
            object clientObj;
            int hr = device.Activate(ref iidAudioClient, CLSCTX_ALL, IntPtr.Zero, out clientObj);
            if (hr != 0 || clientObj == null)
            {
                Console.Error.WriteLine("clipz-win-audio: Activate failed 0x" + hr.ToString("X8"));
                return 1;
            }
            IAudioClient client = (IAudioClient)clientObj;

            ushort blockAlign = (ushort)(channels * 2);
            WAVEFORMATEX fmt = new WAVEFORMATEX
            {
                wFormatTag = 1, // WAVE_FORMAT_PCM
                nChannels = channels,
                nSamplesPerSec = rate,
                wBitsPerSample = 16,
                nBlockAlign = blockAlign,
                nAvgBytesPerSec = rate * blockAlign,
                cbSize = 0
            };

            uint flags = AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
            if (loopback) flags |= AUDCLNT_STREAMFLAGS_LOOPBACK;

            // 100ms buffer (1,000,000 * 100ns units)
            hr = client.Initialize(AUDCLNT_SHAREMODE.SHARED, flags, 1000000, 0, ref fmt, IntPtr.Zero);
            if (hr != 0)
            {
                Console.Error.WriteLine("clipz-win-audio: Initialize failed 0x" + hr.ToString("X8"));
                return 1;
            }

            Guid iidCapture = typeof(IAudioCaptureClient).GUID;
            object capObj;
            hr = client.GetService(ref iidCapture, out capObj);
            if (hr != 0 || capObj == null)
            {
                Console.Error.WriteLine("clipz-win-audio: GetService failed 0x" + hr.ToString("X8"));
                return 1;
            }
            IAudioCaptureClient capture = (IAudioCaptureClient)capObj;

            Thread watcher = new Thread(WatchStdin) { IsBackground = true };
            watcher.Start();

            Stream stdout = Console.OpenStandardOutput();
            int tenMsBytes = (int)(rate / 100) * blockAlign;
            byte[] silence = new byte[tenMsBytes];
            byte[] scratch = new byte[rate * blockAlign];

            hr = client.Start();
            if (hr != 0)
            {
                Console.Error.WriteLine("clipz-win-audio: Start failed 0x" + hr.ToString("X8"));
                return 1;
            }

            long lastAudioTick = Environment.TickCount;
            try
            {
                while (!_stopping)
                {
                    uint packetFrames;
                    if (capture.GetNextPacketSize(out packetFrames) != 0) break;
                    bool wroteAny = false;
                    while (packetFrames > 0 && !_stopping)
                    {
                        IntPtr dataPtr;
                        uint numFrames;
                        uint bufFlags;
                        ulong devPos, qpcPos;
                        if (capture.GetBuffer(out dataPtr, out numFrames, out bufFlags, out devPos, out qpcPos) != 0)
                        {
                            _stopping = true;
                            break;
                        }
                        int byteCount = (int)(numFrames * blockAlign);
                        if (byteCount > 0)
                        {
                            if ((bufFlags & AUDCLNT_BUFFERFLAGS_SILENT) != 0 || dataPtr == IntPtr.Zero)
                            {
                                if (scratch.Length < byteCount) scratch = new byte[byteCount];
                                Array.Clear(scratch, 0, byteCount);
                            }
                            else
                            {
                                if (scratch.Length < byteCount) scratch = new byte[byteCount];
                                Marshal.Copy(dataPtr, scratch, 0, byteCount);
                            }
                            capture.ReleaseBuffer(numFrames);
                            stdout.Write(scratch, 0, byteCount);
                            wroteAny = true;
                        }
                        else
                        {
                            capture.ReleaseBuffer(numFrames);
                        }
                        if (capture.GetNextPacketSize(out packetFrames) != 0) { _stopping = true; break; }
                    }

                    long now = Environment.TickCount;
                    if (wroteAny)
                    {
                        lastAudioTick = now;
                        stdout.Flush();
                    }
                    else if (loopback && (now - lastAudioTick) >= 10)
                    {
                        // WASAPI loopback emits zero packets when speakers are idle; emit steady silence so ffmpeg timestamps never stall.
                        int catchUpTicks = Math.Min(5, (int)((now - lastAudioTick) / 10));
                        for (int i = 0; i < catchUpTicks; i++)
                        {
                            stdout.Write(silence, 0, silence.Length);
                        }
                        stdout.Flush();
                        lastAudioTick += catchUpTicks * 10;
                    }
                    Thread.Sleep(5);
                }
            }
            catch (IOException)
            {
                // Broken pipe: consumer exited cleanly.
            }
            finally
            {
                try { client.Stop(); } catch { }
            }
            return 0;
        }

        public static int Main(string[] args)
        {
            if (args.Length == 0 || args[0] == "status")
                return PrintStatus();

            string mode = args[0].ToLowerInvariant();
            uint rate = mode == "mic" ? 16000u : 48000u;
            ushort channels = mode == "mic" ? (ushort)1 : (ushort)2;
            for (int i = 1; i < args.Length - 1; i++)
            {
                if (args[i] == "--rate") uint.TryParse(args[++i], out rate);
                else if (args[i] == "--channels") ushort.TryParse(args[++i], out channels);
            }
            if (mode == "loopback") return StreamAudio(true, rate, channels);
            if (mode == "mic") return StreamAudio(false, rate, channels);
            Console.Error.WriteLine("Usage: clipz-win-audio [status | loopback | mic]");
            return 2;
        }
    }
}
