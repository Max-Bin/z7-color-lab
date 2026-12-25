// The Mac window around the local web interface: starts the Python program, shows its page,
// and provides menus, file dialogs and drag and drop.
import Cocoa
import UniformTypeIdentifiers
import WebKit

let website = URL(string: "https://max-bin.github.io/z7-color-lab/")!
let releases = URL(string: "https://github.com/Max-Bin/z7-color-lab/releases/latest")!
let latest = URL(string: "https://api.github.com/repos/Max-Bin/z7-color-lab/releases/latest")!
#if arch(arm64)
let download = releases.appendingPathComponent("download/Z7-Color-Lab-Apple-silicon.dmg")
#else
let download = releases.appendingPathComponent("download/Z7-Color-Lab-Intel.dmg")
#endif

/// Menu words. English is the key; add a language by adding a table.
let words: [String: [String: String]] = ["zh": [
    "About Z7 Color Lab": "关于 Z7 Color Lab", "Check for Updates…": "检查更新…", "Hide Z7 Color Lab": "隐藏 Z7 Color Lab", "Hide Others": "隐藏其他",
    "Show All": "全部显示", "Quit Z7 Color Lab": "退出 Z7 Color Lab", "File": "文件", "Open Folder…": "打开文件夹…", "Reload Folder": "重新载入文件夹", "Import Filters…": "导入滤镜…", "Make a Filter from Pictures…": "用照片仿色…", "Choose pictures": "选择照片", "Add": "添加",
    "Export…": "导出…", "Edit": "编辑", "Undo": "撤销", "Redo": "重做", "Cut": "剪切", "Copy": "拷贝", "Paste": "粘贴", "Select All": "全选",
    "View": "显示", "Enter Full Screen": "进入全屏幕", "Window": "窗口", "Minimize": "最小化", "Zoom": "缩放", "Help": "帮助", "Z7 Color Lab Website": "Z7 Color Lab 网站",
    "Choose a photo folder": "选择照片文件夹", "Choose where to export": "选择导出到哪里", "Choose where to save": "选择保存到哪里", "Choose": "选择",
    "Photos are still being exported": "照片还在导出",
    "If you quit now, the remaining photos will be waiting the next time you open Z7 Color Lab.": "如果现在退出，剩下的照片会在下次打开 Z7 Color Lab 时等你继续。",
    "You have the latest version": "已经是最新版本", "Version %@ is available": "有新版本 %@", "You have version %@.": "当前版本是 %@。",
    "Download": "下载", "Later": "以后再说", "Release Notes": "更新说明", "OK": "好",
    "Keep Exporting": "继续导出", "Quit": "退出", "Z7 Color Lab has stopped": "Z7 Color Lab 已停止",
    "Open it again to continue. Your photos are not affected.": "请重新打开。你的照片不受影响。",
]]
var language = Locale.preferredLanguages.lazy.map { String($0.prefix(2)) }.first { $0 == "en" || words[$0] != nil } ?? "en"
func t(_ text: String) -> String { words[language]?[text] ?? text }

/// NP3 files, Lightroom presets and backups.
let filterKinds = ["np3", "xmp", "lrtemplate", "zip"]

func isPicture(_ url: URL) -> Bool {
    let kind = url.pathExtension.lowercased()
    return kind != "nef" && UTType(filenameExtension: kind)?.conforms(to: .image) == true
}

/// Accepts folders, NEF photos, NP3 filters and pictures to match, dropped anywhere on the page.
final class DropView: WKWebView {
    var opened: (([URL]) -> Void)?

    private func files(_ info: NSDraggingInfo) -> [URL] {
        let found = info.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        return found.filter { $0.hasDirectoryPath || (["nef"] + filterKinds).contains($0.pathExtension.lowercased()) || isPicture($0) }
    }
    private func highlight(_ on: Bool) {
        evaluateJavaScript("document.body.classList.toggle('dropping', \(on))")
    }
    override func draggingEntered(_ info: NSDraggingInfo) -> NSDragOperation {
        if files(info).isEmpty { return [] }
        highlight(true)
        return .copy
    }
    override func draggingUpdated(_ info: NSDraggingInfo) -> NSDragOperation { files(info).isEmpty ? [] : .copy }
    override func draggingExited(_ info: NSDraggingInfo?) { highlight(false) }
    override func prepareForDragOperation(_ info: NSDraggingInfo) -> Bool { !files(info).isEmpty }
    override func performDragOperation(_ info: NSDraggingInfo) -> Bool {
        highlight(false)
        opened?(files(info))
        return true
    }
    override func concludeDragOperation(_ info: NSDraggingInfo?) {}
}

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandlerWithReply {
    var window: NSWindow!
    var web: DropView!
    let spinner = NSProgressIndicator()
    let program = Process()
    let keepAlive = Pipe()  // the program quits when this closes, even if the app crashes
    var address: URL?
    var ready = false
    var waiting: [URL] = []
    var quitting = false

    func applicationDidFinishLaunching(_: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
        buildMenus()
        buildWindow()
        startProgram()
        NSApp.activate(ignoringOtherApps: true)
        #if TESTING  // never part of a release: lets a test drive the page
        DistributedNotificationCenter.default().addObserver(forName: .init("z7-picture"), object: nil, queue: .main) { [weak self] note in
            self?.web.takeSnapshot(with: nil) { image, _ in
                guard let data = image?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: data) else { return }
                try? bitmap.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: note.object as! String))
            }
        }
        DistributedNotificationCenter.default().addObserver(forName: .init("z7-test"), object: nil, queue: .main) { [weak self] note in
            self?.web.callAsyncJavaScript(note.object as! String, arguments: [:], in: nil, in: .page) { result in
                try? "\(result)".write(toFile: ProcessInfo.processInfo.environment["Z7_TEST_OUT"]!, atomically: true, encoding: .utf8)
            }
        }
        #endif
    }

    func buildWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1360, height: 880), styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        window.title = "Z7 Color Lab"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.backgroundColor = NSColor(white: 0.2, alpha: 1)
        window.minSize = NSSize(width: 1040, height: 640)
        window.collectionBehavior.insert(.fullScreenPrimary)
        window.delegate = self
        window.isReleasedWhenClosed = false

        let settings = WKWebViewConfiguration()
        settings.websiteDataStore = .nonPersistent()  // the key to the local program is never written to disk
        settings.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "z7")
        web = DropView(frame: window.contentView!.bounds, configuration: settings)
        web.autoresizingMask = [.width, .height]
        web.navigationDelegate = self
        web.uiDelegate = self
        web.registerForDraggedTypes([.fileURL])
        web.opened = { [weak self] in self?.open($0) }
        web.underPageBackgroundColor = window.backgroundColor
        web.isHidden = true

        spinner.style = .spinning
        spinner.frame = NSRect(x: window.contentView!.bounds.midX - 16, y: window.contentView!.bounds.midY - 16, width: 32, height: 32)
        spinner.autoresizingMask = [.minXMargin, .maxXMargin, .minYMargin, .maxYMargin]
        spinner.startAnimation(nil)
        window.contentView!.addSubview(spinner)
        window.contentView!.addSubview(web)
        window.center()
        window.setFrameAutosaveName("main")
        window.makeKeyAndOrderFront(nil)
    }

    // MARK: the Python program

    func startProgram() {
        let output = Pipe()
        program.executableURL = Bundle.main.resourceURL!.appendingPathComponent("program/z7colorlab")
        program.environment = ProcessInfo.processInfo.environment.merging(["Z7COLORLAB_EMBEDDED": "1"]) { $1 }
        program.standardInput = keepAlive
        program.standardOutput = output
        program.standardError = FileHandle.nullDevice
        program.terminationHandler = { [weak self] _ in DispatchQueue.main.async { self?.programStopped() } }
        var text = ""
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            text += String(decoding: handle.availableData, as: UTF8.self)
            guard let end = text.firstIndex(of: "\n"), let url = URL(string: String(text[..<end])) else { return }
            handle.readabilityHandler = nil
            DispatchQueue.main.async {
                self?.address = url
                self?.web.load(URLRequest(url: url))
            }
        }
        do { try program.run() } catch { programStopped() }
    }

    func programStopped() {
        if quitting { return }
        quitting = true
        let alert = NSAlert()
        alert.messageText = t("Z7 Color Lab has stopped")
        alert.informativeText = t("Open it again to continue. Your photos are not affected.")
        alert.addButton(withTitle: t("Quit"))
        alert.runModal()
        NSApp.terminate(nil)
    }

    // MARK: the page

    func webView(_: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if url.host == address?.host, url.port == address?.port { return .allow }
        if url.scheme == "https", action.navigationType == .linkActivated { NSWorkspace.shared.open(url) }
        return .cancel
    }

    func webView(_: WKWebView, createWebViewWith _: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures _: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, url.scheme == "https" { NSWorkspace.shared.open(url) }
        return nil
    }

    func webView(_: WKWebView, runOpenPanelWith options: WKOpenPanelParameters, initiatedByFrame _: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = options.allowsMultipleSelection
        panel.allowedContentTypes = (filterKinds + ["dng"]).compactMap { UTType(filenameExtension: $0) }
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    func webViewWebContentProcessDidTerminate(_: WKWebView) { web.reload() }

    /// Messages from the page: its language (once it is ready to be used), or a request to choose a folder.
    func userContentController(_: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
        guard let body = message.body as? [String: Any] else { return (nil, "?") }
        if let spoken = body["language"] as? String {
            language = spoken
            buildMenus()
        }
        if body["ready"] != nil {
            ready = true
            web.isHidden = false
            spinner.stopAnimation(nil)
            spinner.isHidden = true
            window.makeFirstResponder(web)
            if !waiting.isEmpty { open(waiting); waiting = [] }
        }
        if let left = body["left"] as? Int {
            NSApp.dockTile.badgeLabel = left > 0 ? String(left) : nil
            if left == 0, body["finished"] as? Bool == true { NSApp.requestUserAttention(.informationalRequest) }  // only bounces while in the background
        }
        guard let kind = body["pick"] as? String else { return (nil, nil) }
        let panel = NSOpenPanel()
        if kind == "pictures" {
            panel.allowsMultipleSelection = true
            panel.allowedContentTypes = [.image]
            panel.message = t("Choose pictures")
            panel.prompt = t("Add")
            return (await panel.beginSheetModal(for: window) == .OK ? panel.urls.map(\.path) : nil, nil)
        }
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = kind != "photos"
        panel.message = t(["export": "Choose where to export", "save": "Choose where to save"][kind] ?? "Choose a photo folder")
        panel.prompt = t("Choose")
        let answer = await panel.beginSheetModal(for: window)
        return (answer == .OK ? panel.url?.path : nil, nil)
    }

    func call(_ script: String, _ values: [String: Any] = [:]) {
        web.callAsyncJavaScript(script, arguments: values, in: nil, in: .page)
    }

    func application(_: NSApplication, open urls: [URL]) { open(urls) }

    func open(_ urls: [URL]) {
        guard ready else { waiting += urls; return }
        let filters = urls.filter { filterKinds.contains($0.pathExtension.lowercased()) }.compactMap { url in
            (try? Data(contentsOf: url)).map { ["name": url.lastPathComponent, "data": $0.base64EncodedString()] }
        }
        if !filters.isEmpty { call("dropFilters(files)", ["files": filters]) }
        let pictures = urls.filter { !$0.hasDirectoryPath && isPicture($0) }
        if !pictures.isEmpty { call("dropPictures(paths)", ["paths": pictures.map(\.path)]) }
        if let folder = urls.first(where: { $0.hasDirectoryPath }) ?? urls.first(where: { $0.pathExtension.lowercased() == "nef" })?.deletingLastPathComponent() {
            call("openPath(path)", ["path": folder.path])
        }
    }

    // MARK: menus

    func buildMenus() {
        let bar = NSMenu()
        func menu(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let menu = NSMenu(title: t(title))
            items.forEach(menu.addItem)
            let holder = NSMenuItem()
            holder.submenu = menu
            bar.addItem(holder)
            return menu
        }
        func item(_ title: String, _ action: Selector, _ key: String = "", _ keys: NSEvent.ModifierFlags = .command) -> NSMenuItem {
            let item = NSMenuItem(title: t(title), action: action, keyEquivalent: key)
            item.keyEquivalentModifierMask = keys
            return item
        }
        _ = menu("Z7 Color Lab", [
            item("About Z7 Color Lab", #selector(NSApplication.orderFrontStandardAboutPanel(_:))), item("Check for Updates…", #selector(checkUpdates)), .separator(),
            item("Hide Z7 Color Lab", #selector(NSApplication.hide(_:)), "h"), item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:))), .separator(), item("Quit Z7 Color Lab", #selector(NSApplication.terminate(_:)), "q"),
        ])
        _ = menu("File", [item("Open Folder…", #selector(openFolder), "o"), item("Reload Folder", #selector(reloadFolder), "r"), .separator(), item("Import Filters…", #selector(importFilters), "i"), item("Make a Filter from Pictures…", #selector(makeFilter), "m", [.command, .shift]), .separator(), item("Export…", #selector(export), "e")])
        _ = menu("Edit", [
            item("Undo", Selector(("undo:")), "z"), item("Redo", Selector(("redo:")), "z", [.command, .shift]), .separator(), item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"), item("Paste", #selector(NSText.paste(_:)), "v"), item("Select All", #selector(selectEverything), "a"),
        ])
        _ = menu("View", [item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control])])
        NSApp.windowsMenu = menu("Window", [item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"), item("Zoom", #selector(NSWindow.performZoom(_:)))])
        NSApp.helpMenu = menu("Help", [item("Z7 Color Lab Website", #selector(openWebsite))])
        NSApp.mainMenu = bar
    }

    /// Asks GitHub for the newest version, and only when the user chooses the menu item.
    @objc func checkUpdates() {
        Task { @MainActor in
            var request = URLRequest(url: latest, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
            request.setValue("Z7-Color-Lab", forHTTPHeaderField: "User-Agent")
            guard let (data, _) = try? await URLSession(configuration: .ephemeral).data(for: request),
                  let tag = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["tag_name"] as? String else {
                NSWorkspace.shared.open(releases)
                return
            }
            let newest = tag.hasPrefix("v") ? String(tag.dropFirst()) : tag
            let current = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"
            let alert = NSAlert()
            alert.informativeText = String(format: t("You have version %@."), current)
            guard newest.compare(current, options: .numeric) == .orderedDescending else {
                alert.messageText = t("You have the latest version")
                alert.addButton(withTitle: t("OK"))
                await alert.beginSheetModal(for: window)
                return
            }
            alert.messageText = String(format: t("Version %@ is available"), newest)
            for title in ["Download", "Later", "Release Notes"] { alert.addButton(withTitle: t(title)) }
            switch await alert.beginSheetModal(for: window) {
            case .alertFirstButtonReturn: NSWorkspace.shared.open(download)
            case .alertThirdButtonReturn: NSWorkspace.shared.open(releases)
            default: break
            }
        }
    }
    @objc func reloadFolder() { call("reloadFolder()") }
    @objc func openWebsite() { NSWorkspace.shared.open(website) }
    @objc func openFolder() { call("openFolder()") }
    @objc func makeFilter() { call("openMatch()") }
    @objc func importFilters() { call("importFilters()") }
    @objc func export() { call("openExport()") }
    @objc func selectEverything() { call("selectEverything()") }

    // MARK: quitting

    func windowShouldClose(_: NSWindow) -> Bool {
        NSApp.terminate(nil)
        return false
    }

    func applicationShouldTerminate(_: NSApplication) -> NSApplication.TerminateReply {
        if quitting || !ready { return .terminateNow }
        web.callAsyncJavaScript("return await unfinished()", arguments: [:], in: nil, in: .page) { [self] result in
            guard let count = try? result.get() as? Int, count > 0 else { return leave(true) }
            let alert = NSAlert()
            alert.messageText = t("Photos are still being exported")
            alert.informativeText = t("If you quit now, the remaining photos will be waiting the next time you open Z7 Color Lab.")
            alert.addButton(withTitle: t("Keep Exporting"))
            alert.addButton(withTitle: t("Quit"))
            window.deminiaturize(nil)
            alert.beginSheetModal(for: window) { [self] in leave($0 == .alertSecondButtonReturn) }
        }
        return .terminateLater
    }

    func leave(_ yes: Bool) {
        quitting = yes
        NSApp.reply(toApplicationShouldTerminate: yes)
    }

    func applicationWillTerminate(_: Notification) {
        quitting = true
        try? keepAlive.fileHandleForWriting.close()
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
