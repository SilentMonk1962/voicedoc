// syscap.swift - capture system audio with ScreenCaptureKit (macOS 13+), write AAC .m4a.
//
//   build once:  swiftc -O swift/syscap.swift -o bin/syscap
//   run:         bin/syscap /path/out.m4a      (or: swift swift/syscap.swift /path/out.m4a)
//
// Contract with voicedoc (python):
//   stdout "READY"        capture started
//   stderr "ERROR: ..."   exit 3 (permission denied / no display / start failed), exit 2 usage
//   SIGINT / SIGTERM      stop capture, finalise the file, exit 0
//
// Needs the "Screen & System Audio Recording" permission for the app that
// launches it (Shortcuts). Only system audio is written; the 2x2 video stream
// exists only because ScreenCaptureKit requires a display filter.
//
// NOTE: written without access to a Mac; compile and test it on the Mac first
// (see README, "Verify on your Mac").

import AVFoundation
import CoreMedia
import Foundation
import ScreenCaptureKit

final class AudioSink: NSObject, SCStreamOutput, SCStreamDelegate {
    private let writer: AVAssetWriter
    private var input: AVAssetWriterInput?
    let queue = DispatchQueue(label: "voicedoc.syscap.audio")

    init(url: URL) throws {
        writer = try AVAssetWriter(outputURL: url, fileType: .m4a)
        super.init()
    }

    // Called on `queue` for every audio buffer (video frames are ignored).
    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .audio, sampleBuffer.isValid,
              CMSampleBufferGetNumSamples(sampleBuffer) > 0 else { return }
        if input == nil {
            // Create the writer input lazily from the first buffer so the session
            // starts at that buffer's timestamp.
            let settings: [String: Any] = [
                AVFormatIDKey: kAudioFormatMPEG4AAC,
                AVSampleRateKey: 16000,
                AVNumberOfChannelsKey: 1,
                AVEncoderBitRateKey: 48000,
            ]
            let inp = AVAssetWriterInput(mediaType: .audio, outputSettings: settings)
            inp.expectsMediaDataInRealTime = true
            writer.add(inp)
            writer.startWriting()
            writer.startSession(atSourceTime: CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
            input = inp
        }
        if let inp = input, inp.isReadyForMoreMediaData {
            inp.append(sampleBuffer)
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        FileHandle.standardError.write("ERROR: stream stopped: \(error)\n".data(using: .utf8)!)
    }

    /// Finalise the file. Safe if no audio ever arrived (nothing is written then).
    func finish() async {
        let inp: AVAssetWriterInput? = queue.sync { input }
        guard let inp = inp else { return }
        queue.sync { inp.markAsFinished() }
        await writer.finishWriting()
    }
}

func fail(_ message: String, code: Int32) -> Never {
    FileHandle.standardError.write("ERROR: \(message)\n".data(using: .utf8)!)
    exit(code)
}

guard CommandLine.arguments.count >= 2 else { fail("usage: syscap <out.m4a>", code: 2) }
let outURL = URL(fileURLWithPath: CommandLine.arguments[1])
try? FileManager.default.removeItem(at: outURL)

var activeStream: SCStream?
var sink: AudioSink?

// Handle SIGINT/SIGTERM on the main queue so we can finalise the file.
signal(SIGINT, SIG_IGN)
signal(SIGTERM, SIG_IGN)
let sigint = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
let sigterm = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
func shutdown() {
    Task {
        try? await activeStream?.stopCapture()
        await sink?.finish()
        exit(0)
    }
}
sigint.setEventHandler { shutdown() }
sigterm.setEventHandler { shutdown() }
sigint.resume()
sigterm.resume()

Task {
    do {
        // Throws when Screen Recording permission is missing/declined.
        let content = try await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: false)
        guard let display = content.displays.first else { fail("no display found", code: 4) }

        let filter = SCContentFilter(display: display, excludingWindows: [])
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.excludesCurrentProcessAudio = true
        config.sampleRate = 16000
        config.channelCount = 1
        config.width = 2                      // minimal video; we only want audio
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)

        let s = AudioSink_make(outURL)
        sink = s
        let stream = SCStream(filter: filter, configuration: config, delegate: s)
        try stream.addStreamOutput(s, type: .audio, sampleHandlerQueue: s.queue)
        try stream.addStreamOutput(s, type: .screen, sampleHandlerQueue: s.queue)  // silences "dropping frame" noise
        try await stream.startCapture()
        activeStream = stream
        print("READY")
        fflush(stdout)
    } catch {
        fail("screen capture declined or failed to start: \(error)", code: 3)
    }
}

func AudioSink_make(_ url: URL) -> AudioSink {
    do { return try AudioSink(url: url) } catch { fail("cannot create \(url.path): \(error)", code: 3) }
}

dispatchMain()
