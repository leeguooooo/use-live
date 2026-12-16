import SwiftUI
import AppKit

struct Entry: Codable,Identifiable {
    var id:String { name }
    var name:String
    var group:String
    var available:Bool
    var via:[String]
    var summary:String
    var check:String?
}
struct Step:Codable { var tool:String; var available:Bool;var purpose:String }
struct Inventory:Codable { var tools:[Entry] }
struct Plan:Codable { var steps:[Step] }

enum Local {
    static func call<T:Decodable>(_ args:[String], _ text:String="", _ type:T.Type)throws ->T {
        let binary=Bundle.main.resourceURL!.appendingPathComponent("use-live")
        let p=Process(), output=Pipe(), input=Pipe()
        p.executableURL=URL(fileURLWithPath:"/usr/bin/env")
        var env=ProcessInfo.processInfo.environment
        env["PATH"]=NSHomeDirectory()+"/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:"+(env["PATH"] ?? "")
        p.environment=env
        p.arguments=["python3","-E",binary.path,"family"]+args
        p.standardInput=input;p.standardOutput=output;p.standardError=FileHandle.nullDevice
        try p.run()
        try input.fileHandleForWriting.write(contentsOf:Data((text+"\n").utf8))
        try input.fileHandleForWriting.close()
        let data=output.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus==0 else {throw CocoaError(.fileReadUnknown)}
        return try JSONDecoder().decode(type,from:data)
    }
}
let labels=["memory-use":"查找以前的决定和偏好","profile-use":"核对表单所需资料","bitwarden-use":"检查密码库是否可用","message-use":"检查短信与 iMessage 访问","mail-use":"查找邮件和订单通知","chrome-use":"在浏览器中操作","iphone-use":"操作已配对的 iPhone","android-use":"操作 Android","use-live":"协调多个设备","lark":"使用飞书工作流","wechat-use":"查找微信消息"]
struct Panel:View {
    @State private var tools:[Entry]=[]
    @State private var search=""
    @State private var task=""
    @State private var steps:[Step]=[]
    @State private var note=""
    @State private var busy=false
    var body:some View {
        HStack(spacing:0) {
            VStack(alignment:.leading,spacing:14){
                Label("Use Live",systemImage:"square.stack.3d.up.fill").font(.title2.bold())
                Text("本机工具 · \(tools.filter{$0.available}.count) 个可发现").foregroundStyle(.secondary)
                TextField("搜索工具",text:$search).textFieldStyle(.roundedBorder)
                ScrollView{
                    LazyVStack(alignment:.leading,spacing:12){
                        ForEach(tools.filter{search.isEmpty || $0.name.localizedCaseInsensitiveContains(search) || (labels[$0.name] ?? "").contains(search)}){ t in
                            HStack{
                                Image(systemName:t.available ? "checkmark.circle.fill":"minus.circle").foregroundStyle(t.available ? Color.teal:Color.secondary)
                                Text(t.name).font(.system(.body,design:.monospaced))
                                Spacer()
                            }.accessibilityElement(children:.combine).accessibilityLabel(t.name+(t.available ? " 可发现":" 未发现")).help(t.via.joined(separator:" / "))
                        }
                    }
                }
                Button("刷新工具列表",systemImage:"arrow.clockwise"){ refresh() }.disabled(busy)
            }.padding(22).frame(width:245).background(.thinMaterial)
            Divider()
            VStack(alignment:.leading,spacing:16) {
                Text("规划工作流").font(.largeTitle.bold())
                Text("描述想完成的事，查看本机可用的工具和使用顺序。").foregroundStyle(.secondary)
                HStack {
                    TextField("例如，按上次的地址填写网页表单",text:$task).textFieldStyle(.roundedBorder).onSubmit{ plan() }.accessibilityLabel("任务描述")
                    Button("生成步骤"){plan()}.buttonStyle(.borderedProminent).disabled(busy || task.isEmpty)
                }
                HStack { ForEach(["查询快递","按上次资料填写网页表单","同时控制 iPhone 和安卓"],id:\.self){item in
                    Button(item){task=item;plan()}.controlSize(.small).disabled(busy)
                }}
                Divider()
                if !note.isEmpty {Text(note).foregroundStyle(.secondary)}
                ScrollView{
                    VStack(alignment:.leading,spacing:10){
                        ForEach(Array(steps.enumerated()),id:\.offset){i,step in
                            HStack(spacing:14){
                                Text("\(i+1)").font(.headline).foregroundStyle(Color.teal).frame(width:28,height:28).background(Color.teal.opacity(0.12),in:Circle())
                                VStack(alignment:.leading,spacing:4){Text(labels[step.tool] ?? step.purpose).font(.headline);Text(step.tool).font(.system(.caption,design:.monospaced)).foregroundStyle(.secondary)}
                                Spacer()
                                Text(step.available ? "已发现":"未安装").foregroundStyle(step.available ? Color.teal:Color.orange)
                            }.padding(14).background(Color.secondary.opacity(0.075),in:RoundedRectangle(cornerRadius:12))
                        }
                    }
                }
                HStack {
                    Label("仅在本机规划，不读取私人记录或执行操作",systemImage:"lock.shield").foregroundStyle(.secondary).font(.callout)
                    Spacer()
                    Button("复制步骤"){
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(steps.map{$0.tool+" · "+(labels[$0.tool] ?? $0.purpose)}.joined(separator:"\n"),forType:.string)
                    }.disabled(steps.isEmpty)
                }
            }.padding(28).frame(maxWidth:.infinity,maxHeight:.infinity)
        }.frame(minWidth:900,minHeight:560).onAppear{refresh()}
        .onChange(of:task){ _,_ in if !busy {steps=[];note=""} }
    }
    func refresh(){
        busy=true
        DispatchQueue.global().async {
            let data=try? Local.call(["list"],"",Inventory.self)
            DispatchQueue.main.async {tools=data?.tools ?? [];busy=false;steps=[];note=data==nil ? "工具读取失败，请检查 Python 环境。":"选择示例或输入任务。"}
        }
    }
    func plan(){
        guard !busy && !task.isEmpty else {return}
        let value=task;busy=true
        DispatchQueue.global().async {
            let data=try? Local.call(["route","-"],value,Plan.self)
            DispatchQueue.main.async {
                busy=false
                guard value==task else {steps=[];note="请重新生成步骤。";return}
                steps=data?.steps ?? []
                note=data==nil ? "无法规划，请使用单行简短描述。":(steps.isEmpty ? "没有匹配的工具，请补充应用名称。":"建议步骤 · \(steps.count)")
            }
        }
    }
}
@main struct UseLivePanel:App {
    init(){
        if CommandLine.arguments.contains("--smoke"){
            do {
                let inv=try Local.call(["list"],"",Inventory.self)
                let p=try Local.call(["route","-"],"查询快递",Plan.self)
                print(inv.tools.count,p.steps.map{$0.tool}.joined(separator:","))
                exit(p.steps.map{$0.tool}==["mail-use","message-use","chrome-use"] ? 0:1)
            } catch {exit(2)}
        }
    }
    var body:some Scene {Window("Use Live",id:"use-live"){Panel()}.defaultSize(width:972,height:650)}
}
