// macOS 27 SDK. Persistent local inference broker. The host owns tool authorization.
import Foundation
import FoundationModels

struct Message: Decodable {
    let id: String
    let prompt: String
}
struct Usage: Encodable {
    let input: Int
    let output: Int
    let cached: Int
}
struct Event: Encodable {
    let id: String
    let event: String
    var text: String?
    var usage: Usage?
}
func emit(_ event: Event) throws {
    let payload = try JSONEncoder().encode(event)
    print(String(decoding:payload,as:UTF8.self))
    fflush(stdout)
}
let role = CommandLine.arguments.last ?? ""
guard ["planner","judge"].contains(role) else {exit(2)}
let model = SystemLanguageModel(useCase: role == "planner" ? .general : .contentTagging)
guard case .available = model.availability else {exit(3)}
let instruction = role == "planner" ?
    "Choose exactly one option from a menu of authorized operations. Output the option letter on the first line, then a newline and END. No prose. If uncertain choose X." :
    "Classify execution reports. Output only PASS if all targets matched, FAIL if any failed, UNKNOWN otherwise."
while let line=readLine() {
    guard let msg=try? JSONDecoder().decode(Message.self,from:Data(line.utf8)) else {exit(4)}
    do {
        let session=LanguageModelSession(model:model,instructions:instruction)
        let stream=session.streamResponse(to:msg.prompt,options:GenerationOptions(samplingMode:.greedy,maximumResponseTokens:24))
        var sent=""
        for try await part in stream {
            guard part.content.hasPrefix(sent) else { throw NSError(domain:"nonAppend",code:1) }
            let delta=String(part.content.dropFirst(sent.count))
            if !delta.isEmpty {try emit(Event(id:msg.id,event:"delta",text:delta))}
            sent=part.content
        }
        let usage=session.usage
        try emit(Event(id:msg.id,event:"done",usage:Usage(input:usage.input.totalTokenCount,output:usage.output.totalTokenCount,cached:usage.input.cachedTokenCount)))
    } catch {
        try? emit(Event(id:msg.id,event:"error"))
    }
}
