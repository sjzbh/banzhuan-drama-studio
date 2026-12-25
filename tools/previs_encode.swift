// Encode a directory of PNG frames into an H.264 MP4 using AVFoundation.
//
// Used by darkroom/previs_video.py when ffmpeg is not installed on macOS.
//     swiftc -O tools/previs_encode.swift -o banzhuan-previs-encode
//     banzhuan-previs-encode <frames-dir> <fps> <out.mp4>

import Foundation
import AVFoundation
import CoreGraphics
import ImageIO

let args = CommandLine.arguments
guard args.count >= 4 else {
    fputs("usage: encode <frames-dir> <fps> <out.mp4>\n", stderr)
    exit(2)
}
let framesDir = URL(fileURLWithPath: args[1])
guard let fps = Int32(args[2]), fps > 0 else {
    fputs("invalid fps: \(args[2])\n", stderr)
    exit(2)
}
let outURL = URL(fileURLWithPath: args[3])
let fm = FileManager.default
let files: [URL]
do {
    files = try fm.contentsOfDirectory(at: framesDir, includingPropertiesForKeys: nil)
        .filter { $0.pathExtension.lowercased() == "png" }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }
} catch {
    fputs("cannot read frames dir: \(error.localizedDescription)\n", stderr)
    exit(3)
}
guard let first = files.first else {
    fputs("no png frames\n", stderr)
    exit(3)
}

func loadCG(_ url: URL) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(src, 0, nil)
}

guard let firstImage = loadCG(first) else {
    fputs("cannot read first frame\n", stderr)
    exit(4)
}
let width = firstImage.width
let height = firstImage.height
guard width > 0, height > 0 else {
    fputs("invalid frame size\n", stderr)
    exit(4)
}
if fm.fileExists(atPath: outURL.path) {
    do {
        try fm.removeItem(at: outURL)
    } catch {
        fputs("cannot replace output: \(error.localizedDescription)\n", stderr)
        exit(5)
    }
}

let writer: AVAssetWriter
do {
    writer = try AVAssetWriter(outputURL: outURL, fileType: .mp4)
} catch {
    fputs("cannot create writer: \(error.localizedDescription)\n", stderr)
    exit(5)
}
let settings: [String: Any] = [
    AVVideoCodecKey: AVVideoCodecType.h264,
    AVVideoWidthKey: width,
    AVVideoHeightKey: height,
    AVVideoCompressionPropertiesKey: [
        AVVideoAverageBitRateKey: max(2_500_000, width * height * 6),
        AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
        AVVideoMaxKeyFrameIntervalKey: Int(fps) * 2,
    ],
    AVVideoColorPropertiesKey: [
        AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
        AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
        AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2,
    ],
]
let input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
input.expectsMediaDataInRealTime = false
let attrs: [String: Any] = [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
    kCVPixelBufferWidthKey as String: width,
    kCVPixelBufferHeightKey as String: height,
]
let adaptor = AVAssetWriterInputPixelBufferAdaptor(
    assetWriterInput: input,
    sourcePixelBufferAttributes: attrs
)
guard writer.canAdd(input) else {
    fputs("cannot add video input\n", stderr)
    exit(5)
}
writer.add(input)
guard writer.startWriting() else {
    fputs("startWriting failed: \(String(describing: writer.error))\n", stderr)
    exit(6)
}
writer.startSession(atSourceTime: .zero)

let space = CGColorSpaceCreateDeviceRGB()
var index: Int64 = 0
for file in files {
    while !input.isReadyForMoreMediaData {
        Thread.sleep(forTimeInterval: 0.002)
    }
    guard let image = loadCG(file) else {
        fputs("bad frame \(file.lastPathComponent)\n", stderr)
        exit(7)
    }
    var pbOut: CVPixelBuffer?
    guard let pool = adaptor.pixelBufferPool,
          CVPixelBufferPoolCreatePixelBuffer(kCFAllocatorDefault, pool, &pbOut) == kCVReturnSuccess,
          let pb = pbOut else {
        fputs("pixel buffer failed\n", stderr)
        exit(8)
    }
    CVPixelBufferLockBaseAddress(pb, [])
    if let ctx = CGContext(
        data: CVPixelBufferGetBaseAddress(pb),
        width: width,
        height: height,
        bitsPerComponent: 8,
        bytesPerRow: CVPixelBufferGetBytesPerRow(pb),
        space: space,
        bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
    ) {
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
    }
    CVPixelBufferUnlockBaseAddress(pb, [])
    let time = CMTime(value: index, timescale: fps)
    if !adaptor.append(pb, withPresentationTime: time) {
        fputs("append failed at \(index): \(String(describing: writer.error))\n", stderr)
        exit(9)
    }
    index += 1
}

input.markAsFinished()
let sem = DispatchSemaphore(value: 0)
writer.finishWriting { sem.signal() }
sem.wait()
if writer.status != .completed {
    fputs("finish failed: \(String(describing: writer.error))\n", stderr)
    exit(10)
}
print("ok frames=\(files.count) size=\(width)x\(height) fps=\(fps) path=\(outURL.path)")
