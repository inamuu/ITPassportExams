import AppKit
import Foundation
import Vision

struct Observation: Codable {
    let text: String
    let confidence: Double
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

struct PageResult: Codable {
    let imagePath: String
    let imageWidth: Int
    let imageHeight: Int
    let observations: [Observation]
}

enum OCRToolError: Error {
    case invalidArguments
    case imageLoadFailed(String)
    case cgImageFailed(String)
}

let arguments = Array(CommandLine.arguments.dropFirst())
guard !arguments.isEmpty else {
    fputs("usage: ocr_pages <image1> <image2> ...\n", stderr)
    throw OCRToolError.invalidArguments
}

let encoder = JSONEncoder()
encoder.outputFormatting = [.prettyPrinted, .sortedKeys]

let pageResults: [PageResult] = try arguments.map { imagePath in
    try autoreleasepool {
        let imageURL = URL(fileURLWithPath: imagePath)
        guard let nsImage = NSImage(contentsOf: imageURL) else {
            throw OCRToolError.imageLoadFailed(imagePath)
        }

        var proposedRect = NSRect(origin: .zero, size: nsImage.size)
        guard let cgImage = nsImage.cgImage(
            forProposedRect: &proposedRect,
            context: nil,
            hints: nil
        ) else {
            throw OCRToolError.cgImageFailed(imagePath)
        }

        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["ja-JP", "en-US"]
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        request.minimumTextHeight = 0.005

        let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
        try handler.perform([request])

        let observations = (request.results ?? [])
            .compactMap { observation -> Observation? in
                guard let candidate = observation.topCandidates(1).first else {
                    return nil
                }
                let box = observation.boundingBox
                return Observation(
                    text: candidate.string,
                    confidence: Double(candidate.confidence),
                    x: Double(box.minX),
                    y: Double(box.minY),
                    width: Double(box.width),
                    height: Double(box.height)
                )
            }

        return PageResult(
            imagePath: imagePath,
            imageWidth: cgImage.width,
            imageHeight: cgImage.height,
            observations: observations
        )
    }
}

let output = try encoder.encode(pageResults)
FileHandle.standardOutput.write(output)
