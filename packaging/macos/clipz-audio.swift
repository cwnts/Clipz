// swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos13.0" -o clipz-audio packaging/macos/clipz-audio.swift
//
// The capture helper of Clipz on macOS 13 and newer. ScreenCaptureKit is the one way to record what a Mac plays
// without a virtual audio device, and it delivers the picture on the same clock. So this program captures the screen,
// the system audio and the microphone together and writes them to stdout as one live Matroska stream. ffmpeg reads
// that stream and cuts it into the replay buffer (see clipz/ffbuffer.py). The picture goes from the screen to the
// hardware encoder without ever being copied through the processor.
//
//   clipz-audio status                    permissions, displays and microphones as JSON
//   clipz-audio allow screen|microphone   show the macOS permission prompt; exit code 0 when it is allowed
//   clipz-audio capture [options]         record until stdin closes, so it can never outlive Clipz
//       --display N        1 is the main display            --system-audio       record what the Mac plays
//       --fps N            frames per second                --microphone NAME    "default", a device name or its ID
//       --max-size WxH     scale down to fit                --bitrate KBPS       video bitrate
//       --no-cursor        leave the mouse pointer out
//   clipz-audio listen [--microphone NAME] [--rate HZ]      16-bit mono microphone samples on stdout
//
// Exit codes: 0 stopped on request, 1 failed, 2 wrong arguments, 77 not allowed to record the screen,
// 78 stopped by the user from the macOS menu bar.
// The app that starts this program needs NSMicrophoneUsageDescription in its Info.plist.

import AVFoundation
import CoreAudio
import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit
import VideoToolbox

let audioRate = 48_000
let failed: Int32 = 1
let wrongArguments: Int32 = 2
let noScreenPermission: Int32 = 77
let stoppedByUser: Int32 = 78

func note(_ text: String) {
    FileHandle.standardError.write(Data(("clipz-audio: " + text + "\n").utf8))
}

func finish(_ code: Int32, _ text: String = "") -> Never {
    if !text.isEmpty { note(text) }
    _exit(code)
}

/// Write everything to stdout. False once nobody reads it any more.
func writeOut(_ data: Data) -> Bool {
    data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) -> Bool in
        guard var next = raw.baseAddress else { return true }
        var left = raw.count
        while left > 0 {
            let count = write(STDOUT_FILENO, next, left)
            if count < 0 {
                if errno == EINTR { continue }
                return false
            }
            next += count
            left -= count
        }
        return true
    }
}

/// Active displays, the main one first.
func activeDisplays() -> [CGDirectDisplayID] {
    var ids = [CGDirectDisplayID](repeating: 0, count: 16)
    var count: UInt32 = 0
    guard CGGetActiveDisplayList(16, &ids, &count) == .success else { return [] }
    let main = CGMainDisplayID()
    let active = Array(ids.prefix(Int(count)))
    return active.filter { $0 == main } + active.filter { $0 != main }
}

/// The real pixels of a display, which are more than its points on a Retina screen.
func pixelSize(of display: CGDirectDisplayID) -> (width: Int, height: Int) {
    let points = CGDisplayBounds(display)
    var scale = 1.0
    if let mode = CGDisplayCopyDisplayMode(display), mode.width > 0 {
        scale = Double(mode.pixelWidth) / Double(mode.width)
    }
    return (Int((points.width * scale).rounded()), Int((points.height * scale).rounded()))
}

/// The biggest even size with the same shape that fits the box. H.264 encoders stop at 4096 x 2304.
func fittedSize(_ size: (width: Int, height: Int), into box: (width: Int, height: Int)) -> (width: Int, height: Int) {
    let wide = size.width >= size.height
    var limit = (width: wide ? 4096 : 2304, height: wide ? 2304 : 4096)
    if box.width > 0 { limit.width = min(limit.width, box.width) }
    if box.height > 0 { limit.height = min(limit.height, box.height) }
    let ratio = min(1.0, Double(limit.width) / Double(max(1, size.width)), Double(limit.height) / Double(max(1, size.height)))
    return (max(2, Int(Double(size.width) * ratio) / 2 * 2), max(2, Int(Double(size.height) * ratio) / 2 * 2))
}

// MARK: - Matroska

/// Just enough Matroska for a live stream that is read from a pipe. Times are in steps of 0.1 ms.
final class MatroskaWriter {
    struct Audio {
        let number: Int
        let name: String
    }

    static let steps: Int64 = 10_000  // per second

    private let output = DispatchQueue(label: "clipz.output", qos: .userInitiated)
    private let lock = NSLock()
    private var waiting = 0
    private var clusterStart: Int64?

    private func identifier(_ value: UInt32) -> Data {
        var bytes = withUnsafeBytes(of: value.bigEndian) { Data($0) }
        while bytes.count > 1, bytes[bytes.startIndex] == 0 { bytes = Data(bytes.dropFirst()) }
        return bytes
    }

    private func element(_ id: UInt32, _ payload: Data) -> Data {
        var length = withUnsafeBytes(of: UInt64(payload.count).bigEndian) { Data($0) }
        length[length.startIndex] = 0x01  // an eight byte length
        return identifier(id) + length + payload
    }

    private func element(_ id: UInt32, _ value: UInt64) -> Data {
        element(id, withUnsafeBytes(of: value.bigEndian) { Data($0) })
    }

    private func element(_ id: UInt32, _ text: String) -> Data { element(id, Data(text.utf8)) }

    private func decimal(_ id: UInt32, _ value: Double) -> Data {
        element(id, withUnsafeBytes(of: value.bitPattern.bigEndian) { Data($0) })
    }

    private func openEnded(_ id: UInt32) -> Data { identifier(id) + Data([0x01, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]) }

    private func emit(_ data: Data) {
        lock.lock()
        waiting += data.count
        let backlog = waiting
        lock.unlock()
        if backlog > 128 << 20 { finish(failed, "the recorder cannot keep up with the screen") }
        output.async { [self] in
            if !writeOut(data) { finish(failed) }  // ffmpeg is gone
            lock.lock()
            waiting -= data.count
            lock.unlock()
        }
    }

    func flush() { output.sync {} }

    func start(width: Int, height: Int, fps: Int, avcC: Data, audio: [Audio]) {
        var head = element(
            0x1A45_DFA3,
            element(0x4286, 1) + element(0x42F7, 1) + element(0x42F2, 4) + element(0x42F3, 8) + element(0x4282, "matroska")
                + element(0x4287, 4) + element(0x4285, 2))
        head += openEnded(0x1853_8067)
        let step = UInt64(1_000_000_000 / Self.steps)
        head += element(0x1549_A966, element(0x2AD7B1, step) + element(0x4D80, "Clipz") + element(0x5741, "Clipz"))
        let colour = element(0x55B0, element(0x55B1, 1) + element(0x55B9, 1) + element(0x55BA, 1) + element(0x55BB, 1))
        let picture = element(0xE0, element(0xB0, UInt64(width)) + element(0xBA, UInt64(height)) + colour)
        var entries = element(
            0xAE,
            element(0xD7, 1) + element(0x73C5, 1) + element(0x83, 1) + element(0x9C, 0) + element(0x86, "V_MPEG4/ISO/AVC")
                + element(0x23E383, UInt64(1_000_000_000 / max(1, fps))) + element(0x63A2, avcC) + picture)
        for track in audio {
            let sound = element(0xE1, decimal(0xB5, Double(audioRate)) + element(0x9F, 2) + element(0x6264, 32))
            entries += element(
                0xAE,
                element(0xD7, UInt64(track.number)) + element(0x73C5, UInt64(track.number)) + element(0x83, 2) + element(0x9C, 0)
                    + element(0x86, "A_PCM/FLOAT/IEEE") + element(0x536E, track.name) + sound)
        }
        emit(head + element(0x1654_AE6B, entries))
    }

    func block(track: Int, at time: Int64, key: Bool, _ payload: Data) {
        var relative = time - (clusterStart ?? time)
        var bytes = Data()
        if clusterStart == nil || (track == 1 && key) || relative > 20_000 || relative < -20_000 {
            clusterStart = max(0, time)
            relative = time - max(0, time)
            bytes += openEnded(0x1F43_B675) + element(0xE7, UInt64(max(0, time)))
        }
        let offset = UInt16(bitPattern: Int16(relative))
        let header = Data([0x80 | UInt8(track), UInt8(offset >> 8), UInt8(offset & 0xFF), key ? 0x80 : 0x00])
        bytes += element(0xA3, header + payload)
        emit(bytes)
    }
}

// MARK: - Sound

/// The samples as interleaved 32-bit floats in two channels.
func stereoFloats(_ sample: CMSampleBuffer) -> Data? {
    let frames = sample.numSamples
    guard frames > 0, let format = sample.formatDescription?.audioStreamBasicDescription,
        format.mFormatFlags & kAudioFormatFlagIsFloat != 0, format.mBitsPerChannel == 32
    else { return nil }
    let planar = format.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0
    let channels = max(1, Int(format.mChannelsPerFrame))
    var result = [Float32](repeating: 0, count: frames * 2)
    do {
        try sample.withAudioBufferList { list, _ in
            guard let first = list.first?.mData?.assumingMemoryBound(to: Float32.self) else { return }
            if planar {
                let second = (list.count > 1 ? list[1].mData?.assumingMemoryBound(to: Float32.self) : nil) ?? first
                for index in 0..<frames {
                    result[index * 2] = first[index]
                    result[index * 2 + 1] = second[index]
                }
            } else {
                for index in 0..<frames {
                    result[index * 2] = first[index * channels]
                    result[index * 2 + 1] = first[index * channels + (channels > 1 ? 1 : 0)]
                }
            }
        }
    } catch { return nil }
    return result.withUnsafeBytes { Data($0) }
}

final class Microphone: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate {
    private let wanted: String
    private let settings: [String: Any]
    private let deliver: (CMSampleBuffer, CMTime) -> Void
    private let samples: DispatchQueue
    private let control = DispatchQueue(label: "clipz.microphone")
    private let host = CMClockGetHostTimeClock()
    private var session: AVCaptureSession?
    private var device: AVCaptureDevice?

    init(_ wanted: String, rate: Int, channels: Int, bits: Int, queue: DispatchQueue, deliver: @escaping (CMSampleBuffer, CMTime) -> Void) {
        self.wanted = wanted
        self.samples = queue
        self.deliver = deliver
        settings = [
            AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: rate, AVNumberOfChannelsKey: channels,
            AVLinearPCMBitDepthKey: bits, AVLinearPCMIsFloatKey: bits == 32, AVLinearPCMIsNonInterleaved: false,
            AVLinearPCMIsBigEndianKey: false,
        ]
        super.init()
    }

    static var all: [AVCaptureDevice] { AVCaptureDevice.devices(for: .audio) }

    private static func isBluetooth(_ device: AVCaptureDevice) -> Bool {
        let kind = UInt32(bitPattern: device.transportType)
        return kind == kAudioDeviceTransportTypeBluetooth || kind == kAudioDeviceTransportTypeBluetoothLE
    }

    static func pick(_ wanted: String) -> AVCaptureDevice? {
        let devices = all
        if !wanted.isEmpty, wanted != "default" {
            if let match = devices.first(where: { $0.uniqueID == wanted || $0.localizedName == wanted }) { return match }
            note("the microphone \"\(wanted)\" is not connected, so the default one is used")
        }
        guard let standard = AVCaptureDevice.default(for: .audio) else { return devices.first }
        // A Bluetooth headset drops to telephone quality for as long as its microphone is open, which is always here.
        if isBluetooth(standard),
            let builtIn = devices.first(where: { UInt32(bitPattern: $0.transportType) == kAudioDeviceTransportTypeBuiltIn })
        {
            return builtIn
        }
        return standard
    }

    func start() {
        let center = NotificationCenter.default
        for name in [Notification.Name.AVCaptureDeviceWasDisconnected, .AVCaptureSessionRuntimeError] {
            center.addObserver(forName: name, object: nil, queue: nil) { [weak self] event in self?.lost(event) }
        }
        control.async { self.open() }
    }

    private func open() {
        guard let device = Microphone.pick(wanted) else { return note("no microphone is connected") }
        do {
            let session = AVCaptureSession()
            let input = try AVCaptureDeviceInput(device: device)
            let output = AVCaptureAudioDataOutput()
            output.audioSettings = settings
            output.setSampleBufferDelegate(self, queue: samples)
            guard session.canAddInput(input), session.canAddOutput(output) else {
                return note("the microphone \"\(device.localizedName)\" cannot be used")
            }
            session.addInput(input)
            session.addOutput(output)
            self.session = session
            self.device = device
            session.startRunning()
            note("microphone: \(device.localizedName)")
        } catch {
            note("the microphone \"\(device.localizedName)\" could not be opened: \(error.localizedDescription)")
        }
    }

    private func lost(_ event: Notification) {
        control.asyncAfter(deadline: .now() + 1) { [weak self] in
            guard let self, let session = self.session else { return }
            if event.name == .AVCaptureDeviceWasDisconnected, self.device?.isConnected == true { return }
            session.stopRunning()
            self.session = nil
            self.open()
        }
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer, from connection: AVCaptureConnection) {
        let clock = session?.synchronizationClock ?? host
        deliver(sample, CMSyncConvertTime(sample.presentationTimeStamp, from: clock, to: host))
    }
}

// MARK: - Recording

struct Options {
    var display = 1
    var fps = 60
    var maxSize = (width: 0, height: 0)
    var bitrate = 20_000
    var cursor = true
    var systemAudio = false
    var microphone: String?
    var rate = 16_000
}

final class Recorder: NSObject, SCStreamOutput, SCStreamDelegate {
    private final class Track {
        let number: Int
        let name: String
        var next = CMTime.invalid
        init(_ number: Int, _ name: String) {
            self.number = number
            self.name = name
        }
    }

    private let options: Options
    private let queue = DispatchQueue(label: "clipz.capture", qos: .userInteractive)
    private let host = CMClockGetHostTimeClock()
    private let writer = MatroskaWriter()
    private var size = (width: 0, height: 0)
    private var stream: SCStream?
    private var encoder: VTCompressionSession?
    private var microphone: Microphone?
    private var system: Track?
    private var voice: Track?
    private var timer: DispatchSourceTimer?
    private var origin = CMTime.invalid  // the time of the first picture; valid once the stream has begun
    private var lastImage: CVImageBuffer?
    private var lastTime = CMTime.invalid
    private var lastKey = CMTime.invalid
    private var encodeErrors = 0
    private var stopping = false
    private var heard = CMTime.invalid  // when macOS last sent anything
    private var reportsIdle = false  // it also says so when nothing on the screen has changed

    init(_ options: Options) {
        self.options = options
        super.init()
        var number = 2
        if options.systemAudio {
            system = Track(number, "System audio")
            number += 1
        }
        if options.microphone != nil { voice = Track(number, "Microphone") }
    }

    // MARK: Starting and stopping

    func start() async {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            let ids = activeDisplays()
            let wanted = options.display >= 1 && options.display <= ids.count ? ids[options.display - 1] : CGMainDisplayID()
            guard let display = content.displays.first(where: { $0.displayID == wanted }) ?? content.displays.first else {
                finish(failed, "there is no display to record")
            }
            size = fittedSize(pixelSize(of: display.displayID), into: options.maxSize)
            try createEncoder()
            do {
                try await startStream(display, audio: options.systemAudio)
            } catch where options.systemAudio && (error as? SCStreamError)?.code != .userDeclined {
                note("system audio is not available (\(error.localizedDescription)), recording without it")
                try await startStream(display, audio: false)
            }
        } catch {
            if (error as? SCStreamError)?.code == .userDeclined { finish(noScreenPermission, "macOS does not allow recording the screen") }
            finish(failed, "the screen could not be recorded: \(error.localizedDescription)")
        }
        if let name = options.microphone, let voice {
            let microphone = Microphone(name, rate: audioRate, channels: 2, bits: 32, queue: queue) { [weak self] sample, time in
                self?.sound(sample, at: time, on: voice)
            }
            self.microphone = microphone
            microphone.start()
        }
        queue.async { self.startTimer() }
        note("recording \(size.width)x\(size.height) at \(options.fps) fps")
    }

    private func startStream(_ display: SCDisplay, audio: Bool) async throws {
        let config = SCStreamConfiguration()
        config.width = size.width
        config.height = size.height
        config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(options.fps))
        config.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        config.colorMatrix = kCVImageBufferYCbCrMatrix_ITU_R_709_2
        config.colorSpaceName = CGColorSpace.sRGB
        config.showsCursor = options.cursor
        config.queueDepth = 8
        config.capturesAudio = audio
        config.sampleRate = audioRate
        config.channelCount = 2
        config.excludesCurrentProcessAudio = true
        if #available(macOS 14.0, *) { config.captureResolution = .best }
        let stream = SCStream(filter: SCContentFilter(display: display, excludingWindows: []), configuration: config, delegate: self)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        if audio { try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: queue) }
        try await stream.startCapture()
        self.stream = stream
    }

    private func createEncoder() throws {
        var session: VTCompressionSession?
        let status = VTCompressionSessionCreate(
            allocator: nil, width: Int32(size.width), height: Int32(size.height), codecType: kCMVideoCodecType_H264,
            encoderSpecification: nil, imageBufferAttributes: nil, compressedDataAllocator: nil, outputCallback: nil, refcon: nil,
            compressionSessionOut: &session)
        guard status == noErr, let session else { finish(failed, "the video encoder could not start (error \(status))") }
        let bits = options.bitrate * 1000
        let wishes: [(CFString, Any)] = [
            (kVTCompressionPropertyKey_RealTime, true),
            (kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_H264_High_AutoLevel),
            (kVTCompressionPropertyKey_AllowFrameReordering, false),
            (kVTCompressionPropertyKey_AverageBitRate, bits),
            (kVTCompressionPropertyKey_DataRateLimits, [bits / 8 * 3 / 2, 1] as [Int]),
            (kVTCompressionPropertyKey_ExpectedFrameRate, options.fps),
            (kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, 2),
            (kVTCompressionPropertyKey_MaxKeyFrameInterval, options.fps * 2),
            (kVTCompressionPropertyKey_ColorPrimaries, kCVImageBufferColorPrimaries_ITU_R_709_2),
            (kVTCompressionPropertyKey_TransferFunction, kCVImageBufferTransferFunction_ITU_R_709_2),
            (kVTCompressionPropertyKey_YCbCrMatrix, kCVImageBufferYCbCrMatrix_ITU_R_709_2),
        ]
        for (key, value) in wishes { VTSessionSetProperty(session, key: key, value: value as CFTypeRef) }
        VTCompressionSessionPrepareToEncodeFrames(session)
        encoder = session
    }

    func stop(_ code: Int32 = 0, _ text: String = "") {
        queue.async { [self] in
            if stopping { return }
            stopping = true
            timer?.cancel()
            if !text.isEmpty { note(text) }
            Task {
                try? await stream?.stopCapture()
                if let encoder { VTCompressionSessionCompleteFrames(encoder, untilPresentationTimeStamp: .invalid) }
                // Pictures leave the encoder through the capture queue, then the output queue.
                queue.async { [self] in
                    writer.flush()
                    finish(code)
                }
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + 3) { finish(code) }
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        if (error as? SCStreamError)?.code == .userStopped {
            stop(stoppedByUser, "the recording was stopped from the macOS menu bar")
        } else {
            stop(failed, "macOS stopped the recording: \(error.localizedDescription)")
        }
    }

    // MARK: Picture

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard sample.isValid, !stopping else { return }
        heard = CMClockGetTime(host)
        if type == .screen {
            // Frames without a picture only say that nothing changed on the screen.
            guard let image = sample.imageBuffer else {
                reportsIdle = true
                return
            }
            encode(image, at: sample.presentationTimeStamp)
        } else if type == .audio, let system {
            sound(sample, at: sample.presentationTimeStamp, on: system)
        }
    }

    private func encode(_ image: CVImageBuffer, at time: CMTime) {
        guard let encoder else { return }
        var stamp = time
        if lastTime.isValid, stamp <= lastTime { stamp = lastTime + CMTime(value: 1, timescale: 1000) }
        lastImage = image
        lastTime = stamp
        var frame: CFDictionary?
        if !lastKey.isValid || (stamp - lastKey).seconds >= 2 {
            lastKey = stamp
            frame = [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary
        }
        VTCompressionSessionEncodeFrame(
            encoder, imageBuffer: image, presentationTimeStamp: stamp, duration: .invalid, frameProperties: frame, infoFlagsOut: nil
        ) { [weak self] status, _, sample in
            guard let self else { return }
            self.queue.async { self.encoded(status, sample) }
        }
    }

    private func encoded(_ status: OSStatus, _ sample: CMSampleBuffer?) {
        guard status == noErr, let sample, let block = sample.dataBuffer else {
            encodeErrors += 1
            if encodeErrors == 60 { stop(failed, "the video encoder stopped working (error \(status))") }
            return
        }
        encodeErrors = 0
        let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[CFString: Any]]
        let key = !(info?.first?[kCMSampleAttachmentKey_NotSync] as? Bool ?? false)
        if !origin.isValid {
            guard key, let format = sample.formatDescription,
                let atoms = CMFormatDescriptionGetExtension(
                    format, extensionKey: kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms) as? [String: Any],
                let avcC = atoms["avcC"] as? Data
            else { return }
            origin = sample.presentationTimeStamp
            let tracks = [system, voice].compactMap { $0 }
            for track in tracks { track.next = origin }
            writer.start(
                width: size.width, height: size.height, fps: options.fps, avcC: avcC,
                audio: tracks.map { MatroskaWriter.Audio(number: $0.number, name: $0.name) })
        }
        var bytes = Data(count: CMBlockBufferGetDataLength(block))
        let copied = bytes.withUnsafeMutableBytes { raw -> OSStatus in
            guard let target = raw.baseAddress else { return -1 }
            return CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: raw.count, destination: target)
        }
        if copied == noErr { writer.block(track: 1, at: steps(sample.presentationTimeStamp), key: key, bytes) }
    }

    private func steps(_ time: CMTime) -> Int64 {
        Int64(((time - origin).seconds * Double(MatroskaWriter.steps)).rounded())
    }

    // MARK: Sound

    private func sound(_ sample: CMSampleBuffer, at time: CMTime, on track: Track) {
        guard origin.isValid, !stopping, var data = stereoFloats(sample) else { return }
        let end = time + CMTime(value: CMTimeValue(data.count / 8), timescale: CMTimeScale(audioRate))
        if end <= track.next { return }  // silence already took its place
        var start = time
        let early = (track.next - time).seconds
        if early > 0.001 {
            data = data.dropFirst(min(data.count, Int(early * Double(audioRate)) * 8))
            start = track.next
        } else if early < -0.05 {
            silence(track, until: time)  // the device paused for a moment
        }
        writer.block(track: track.number, at: steps(start), key: true, Data(data))
        track.next = end
    }

    private func silence(_ track: Track, until end: CMTime) {
        while (end - track.next).seconds > 0.0005 {
            let frames = min(audioRate / 10, Int((end - track.next).seconds * Double(audioRate)))
            if frames <= 0 { return }
            writer.block(track: track.number, at: steps(track.next), key: true, Data(count: frames * 8))
            track.next = track.next + CMTime(value: CMTimeValue(frames), timescale: CMTimeScale(audioRate))
        }
    }

    // MARK: Nothing happening

    /// A still screen sends no pictures and a silent Mac may send no sound. Keep every track moving anyway, so that the
    /// replay buffer stays complete and always reaches up to now.
    private func startTimer() {
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 0.1, repeating: 0.1, leeway: .milliseconds(20))
        let began = CMClockGetTime(host)
        timer.setEventHandler { [weak self] in
            guard let self, !self.stopping else { return }
            let now = CMClockGetTime(self.host)
            if let image = self.lastImage, (now - self.lastTime).seconds > 0.2 {
                self.encode(image, at: now - CMTime(value: 50, timescale: 1000))
            }
            guard self.origin.isValid else {
                if (now - began).seconds > 10 { self.stop(failed, "macOS sent no picture of the screen") }
                return
            }
            // After waking up a stream can stay silent for good. Clipz starts a new one when this program ends.
            if self.reportsIdle, (now - self.heard).seconds > 15 { self.stop(failed, "macOS stopped sending pictures of the screen") }
            for track in [self.system, self.voice].compactMap({ $0 }) where (now - track.next).seconds > 0.5 {
                self.silence(track, until: now - CMTime(value: 250, timescale: 1000))
            }
        }
        timer.resume()
        self.timer = timer
    }
}

// MARK: - Commands

func microphoneState() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "allowed"
    case .notDetermined: return "undecided"
    default: return "denied"
    }
}

func status() -> Never {
    let version = ProcessInfo.processInfo.operatingSystemVersion
    let main = CGMainDisplayID()
    let standard = AVCaptureDevice.default(for: .audio)?.uniqueID
    let report: [String: Any] = [
        "macos": "\(version.majorVersion).\(version.minorVersion)",
        "screen": CGPreflightScreenCaptureAccess(),
        "microphone": microphoneState(),
        "displays": activeDisplays().enumerated().map { index, id -> [String: Any] in
            let size = pixelSize(of: id)
            return ["number": index + 1, "width": size.width, "height": size.height, "main": id == main]
        },
        "microphones": Microphone.all.map { ["id": $0.uniqueID, "name": $0.localizedName, "default": $0.uniqueID == standard] },
    ]
    let json = (try? JSONSerialization.data(withJSONObject: report, options: [.sortedKeys])) ?? Data("{}".utf8)
    _ = writeOut(json + Data("\n".utf8))
    _exit(0)
}

func allow(_ what: String) -> Never {
    if what == "screen" {
        finish(CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess() ? 0 : failed)
    }
    guard what == "microphone" else { finish(wrongArguments, "allow what? screen or microphone") }
    AVCaptureDevice.requestAccess(for: .audio) { granted in finish(granted ? 0 : failed) }
    dispatchMain()
}

/// Call `stop` when Clipz closes our stdin or asks us to end.
var signals: [DispatchSourceSignal] = []
func stopWhenAsked(_ stop: @escaping () -> Void) {
    signal(SIGPIPE, SIG_IGN)
    for number in [SIGINT, SIGTERM, SIGHUP] {
        signal(number, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: number, queue: .global())
        source.setEventHandler(handler: stop)
        source.resume()
        signals.append(source)
    }
    Thread.detachNewThread {
        var buffer = [UInt8](repeating: 0, count: 256)
        while true {
            let count = read(STDIN_FILENO, &buffer, buffer.count)
            if count == 0 || (count < 0 && errno != EINTR) { break }
        }
        stop()
    }
}

func parse(_ arguments: [String]) -> Options {
    var options = Options()
    var rest = arguments[...]
    func value(_ name: String) -> String {
        guard let next = rest.popFirst() else { finish(wrongArguments, "\(name) needs a value") }
        return next
    }
    func number(_ name: String, _ range: ClosedRange<Int>) -> Int {
        let text = value(name)
        guard let number = Int(text) else { finish(wrongArguments, "\(name) needs a number, not \"\(text)\"") }
        return min(max(number, range.lowerBound), range.upperBound)
    }
    while let name = rest.popFirst() {
        switch name {
        case "--display": options.display = number(name, 1...16)
        case "--fps": options.fps = number(name, 1...240)
        case "--bitrate": options.bitrate = number(name, 500...200_000)
        case "--rate": options.rate = number(name, 8_000...96_000)
        case "--no-cursor": options.cursor = false
        case "--system-audio": options.systemAudio = true
        case "--microphone": options.microphone = value(name)
        case "--max-size":
            let parts = value(name).lowercased().split(separator: "x").compactMap { Int($0) }
            if parts.count == 2 { options.maxSize = (max(0, parts[0]), max(0, parts[1])) }
        default: finish(wrongArguments, "unknown option \(name)")
        }
    }
    return options
}

let arguments = Array(CommandLine.arguments.dropFirst())
switch arguments.first {
case "status": status()
case "allow": allow(arguments.dropFirst().first ?? "")
case "capture":
    let options = parse(Array(arguments.dropFirst()))
    guard CGPreflightScreenCaptureAccess() else { finish(noScreenPermission, "macOS does not allow recording the screen") }
    let recorder = Recorder(options)
    let activity = ProcessInfo.processInfo.beginActivity(
        options: [.userInitiatedAllowingIdleSystemSleep, .latencyCritical], reason: "Recording the screen")
    stopWhenAsked { recorder.stop() }
    Task { await recorder.start() }
    withExtendedLifetime(activity) { dispatchMain() }
case "listen":
    let options = parse(Array(arguments.dropFirst()))
    guard microphoneState() == "allowed" else { finish(failed, "macOS does not allow using the microphone") }
    let microphone = Microphone(
        options.microphone ?? "default", rate: options.rate, channels: 1, bits: 16, queue: DispatchQueue(label: "clipz.listen")
    ) { sample, _ in
        guard let block = sample.dataBuffer else { return }
        var bytes = Data(count: CMBlockBufferGetDataLength(block))
        let copied = bytes.withUnsafeMutableBytes { raw -> OSStatus in
            guard let target = raw.baseAddress else { return -1 }
            return CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: raw.count, destination: target)
        }
        if copied == noErr, !writeOut(bytes) { finish(failed) }
    }
    stopWhenAsked { finish(0) }
    microphone.start()
    dispatchMain()
default: finish(wrongArguments, "usage: clipz-audio status | allow screen|microphone | capture [options] | listen [options]")
}
