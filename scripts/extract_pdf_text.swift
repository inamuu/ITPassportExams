import Foundation
import PDFKit

enum PDFTextError: Error {
    case invalidArguments
    case openFailed(String)
}

let arguments = Array(CommandLine.arguments.dropFirst())
guard arguments.count == 1 else {
    fputs("usage: extract_pdf_text <pdf>\n", stderr)
    throw PDFTextError.invalidArguments
}

let pdfPath = arguments[0]
let pdfURL = URL(fileURLWithPath: pdfPath)
guard let document = PDFDocument(url: pdfURL) else {
    throw PDFTextError.openFailed(pdfPath)
}

let fullText = (0..<document.pageCount)
    .compactMap { document.page(at: $0)?.string }
    .joined(separator: "\n")

FileHandle.standardOutput.write(Data(fullText.utf8))
