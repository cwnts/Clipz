// Self-contained Windows Core Audio (WASAPI) loopback & microphone capture helper for Clipz.
// Compiles with Windows' built-in .NET Framework csc.exe (zero external SDKs, drivers, Stereo Mix, or VB-Cable):
//   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /optimize+ /out:clipz-win-audio.exe clipz_win_audio.cs
//
// Commands:
//   clipz-win-audio status                   -> JSON {"loopback":true,"speaker":"...","microphone":"..."}
//   clipz-win-audio loopback [--rate 48000]  -> 16-bit stereo PCM (s16le) of default speaker output on stdout.
//       Silence while nothing plays or no speaker is connected. Follows the default device when it changes.
//   clipz-win-audio mic [--rate 16000] [--channels 1] -> 16-bit PCM of default microphone on stdout
//
// Exits cleanly when stdin closes or stdout pipe breaks, so it never outlives Clipz.

using System;
using System.Diagnostics;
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

    // 24 bytes on 64-bit Windows. Anything smaller lets GetValue write past the end.
    [StructLayout(LayoutKind.Explicit, Size = 24)]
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
        [PreserveSig] int EnumAudioEndpoints(EDataFlow dataFlow, uint dwStateMask, out IntPtr ppDevices);
        [PreserveSig] int GetDefaultAudioEndpoint(EDataFlow dataFlow, ERole role, out IMMDevice ppEndpoint);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDevice
    {
        [PreserveSig] int Activate(ref Guid iid, uint dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
        [PreserveSig] int OpenPropertyStore(uint stgmAccess, out IPropertyStore ppProperties);
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
        [PreserveSig] int GetState(out uint pdwState);
    }

    [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint cProps);
        [PreserveSig] int GetAt(uint iProp, out PROPERTYKEY pkey);
        [PreserveSig] int GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        [PreserveSig] int Initialize(AUDCLNT_SHAREMODE ShareMode, uint StreamFlags, long hnsBufferDuration, long hnsPeriodicity, ref WAVEFORMATEX pFormat, IntPtr AudioSessionGuid);
        [PreserveSig] int GetBufferSize(out uint pNumBufferFrames);
        [PreserveSig] int GetStreamLatency(out long phnsLatency);
        [PreserveSig] int GetCurrentPadding(out uint pNumPaddingFrames);
        [PreserveSig] int IsFormatSupported(AUDCLNT_SHAREMODE ShareMode, ref WAVEFORMATEX pFormat, IntPtr ppClosestMatch);
        [PreserveSig] int GetMixFormat(out IntPtr ppDeviceFormat);
        [PreserveSig] int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        [PreserveSig] int Start();
        [PreserveSig] int Stop();
        [PreserveSig] int Reset();
        [PreserveSig] int SetEventHandle(IntPtr eventHandle);
        [PreserveSig] int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        [PreserveSig] int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        [PreserveSig] int ReleaseBuffer(uint NumFramesRead);
        [PreserveSig] int GetNextPacketSize(out uint pNumFramesInNextPacket);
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
                if (store.GetValue(ref key, out pv) == 0)
                {
                    try
                    {
                        if (pv.vt == 31 && pv.pwszVal != IntPtr.Zero) return Marshal.PtrToStringUni(pv.pwszVal) ?? "";
                    }
                    finally { PropVariantClear(ref pv); }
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

        private static Stream _out;
        private static uint _rate;
        private static int _blockAlign;
        private static long _framesWritten;
        private static readonly Stopwatch _clock = new Stopwatch();

        private static int Fail(string step, int hr)
        {
            Console.Error.WriteLine("clipz-win-audio: " + step + " failed 0x" + hr.ToString("X8"));
            return hr == 0 ? -1 : hr;
        }

        // Keeps the stream as long as the time that has passed, so that sound and picture stay together.
        private static void FillWithSilence()
        {
            long missing = _clock.ElapsedMilliseconds * _rate / 1000 - _framesWritten;
            if (missing <= 0) return;
            byte[] silence = new byte[Math.Min(missing, _rate) * _blockAlign];
            _out.Write(silence, 0, silence.Length);
            _out.Flush();
            _framesWritten += missing; // after a longer gap, such as standby, go on from now
        }

        private static string DefaultId(IMMDeviceEnumerator enumerator, EDataFlow flow)
        {
            IMMDevice device = TryGetDefault(enumerator, flow);
            string id;
            return device != null && device.GetId(out id) == 0 ? id : "";
        }

        // Streams one device until it goes away, another one becomes the default, or Clipz is done. 0 means: go on with the next.
        private static int StreamDevice(IMMDeviceEnumerator enumerator, bool loopback, ushort channels)
        {
            EDataFlow flow = loopback ? EDataFlow.eRender : EDataFlow.eCapture;
            IMMDevice device = TryGetDefault(enumerator, flow);
            if (device == null) return -1;
            string id;
            if (device.GetId(out id) != 0) id = "";

            Guid iidAudioClient = typeof(IAudioClient).GUID;
            object clientObj;
            int hr = device.Activate(ref iidAudioClient, CLSCTX_ALL, IntPtr.Zero, out clientObj);
            if (hr != 0 || clientObj == null) return Fail("Activate", hr);
            IAudioClient client = (IAudioClient)clientObj;
            try
            {
                WAVEFORMATEX fmt = new WAVEFORMATEX
                {
                    wFormatTag = 1, // WAVE_FORMAT_PCM
                    nChannels = channels,
                    nSamplesPerSec = _rate,
                    wBitsPerSample = 16,
                    nBlockAlign = (ushort)_blockAlign,
                    nAvgBytesPerSec = _rate * (uint)_blockAlign,
                    cbSize = 0
                };
                uint flags = AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
                if (loopback) flags |= AUDCLNT_STREAMFLAGS_LOOPBACK;

                // 200ms buffer (2,000,000 * 100ns units)
                hr = client.Initialize(AUDCLNT_SHAREMODE.SHARED, flags, 2000000, 0, ref fmt, IntPtr.Zero);
                if (hr != 0) return Fail("Initialize", hr);

                Guid iidCapture = typeof(IAudioCaptureClient).GUID;
                object capObj;
                hr = client.GetService(ref iidCapture, out capObj);
                if (hr != 0 || capObj == null) return Fail("GetService", hr);
                IAudioCaptureClient capture = (IAudioCaptureClient)capObj;

                hr = client.Start();
                if (hr != 0) return Fail("Start", hr);

                byte[] scratch = new byte[_rate * _blockAlign];
                long lastSound = _clock.ElapsedMilliseconds, lastLook = lastSound;
                while (!_stopping)
                {
                    uint packetFrames;
                    if (capture.GetNextPacketSize(out packetFrames) != 0) return 0; // unplugged
                    bool wroteAny = false;
                    while (packetFrames > 0 && !_stopping)
                    {
                        IntPtr dataPtr;
                        uint numFrames;
                        uint bufFlags;
                        ulong devPos, qpcPos;
                        if (capture.GetBuffer(out dataPtr, out numFrames, out bufFlags, out devPos, out qpcPos) != 0) return 0;
                        int byteCount = (int)numFrames * _blockAlign;
                        if (scratch.Length < byteCount) scratch = new byte[byteCount];
                        if ((bufFlags & AUDCLNT_BUFFERFLAGS_SILENT) != 0 || dataPtr == IntPtr.Zero)
                            Array.Clear(scratch, 0, byteCount);
                        else
                            Marshal.Copy(dataPtr, scratch, 0, byteCount);
                        capture.ReleaseBuffer(numFrames);
                        _out.Write(scratch, 0, byteCount);
                        _framesWritten += numFrames;
                        wroteAny = true;
                        if (capture.GetNextPacketSize(out packetFrames) != 0) return 0;
                    }

                    long now = _clock.ElapsedMilliseconds;
                    if (wroteAny)
                    {
                        lastSound = now;
                        _out.Flush();
                    }
                    else if (loopback && now - lastSound >= 50)
                    {
                        FillWithSilence(); // WASAPI sends nothing at all while nothing plays
                    }
                    if (now - lastLook >= 2000)
                    {
                        lastLook = now;
                        if (DefaultId(enumerator, flow) != id) return 0;
                    }
                    Thread.Sleep(5);
                }
                return 0;
            }
            finally
            {
                client.Stop();
                Marshal.ReleaseComObject(clientObj);
            }
        }

        private static int StreamAudio(bool loopback, uint rate, ushort channels)
        {
            var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
            if (!loopback && TryGetDefault(enumerator, EDataFlow.eCapture) == null)
            {
                Console.Error.WriteLine("clipz-win-audio: no microphone available");
                return 1;
            }
            Thread watcher = new Thread(WatchStdin) { IsBackground = true };
            watcher.Start();
            _out = Console.OpenStandardOutput();
            _rate = rate;
            _blockAlign = channels * 2;
            _clock.Start();
            try
            {
                while (!_stopping)
                {
                    if (StreamDevice(enumerator, loopback, channels) == 0)
                    {
                        Thread.Sleep(50);
                        continue;
                    }
                    if (!loopback) return 1;
                    for (int i = 0; i < 20 && !_stopping; i++) // look for a speaker again in a second
                    {
                        FillWithSilence();
                        Thread.Sleep(50);
                    }
                }
            }
            catch (IOException)
            {
                // Broken pipe: consumer exited cleanly.
            }
            return 0;
        }

        public static int Main(string[] args)
        {
            try { Console.OutputEncoding = new UTF8Encoding(false); } catch (IOException) { } // device names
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
