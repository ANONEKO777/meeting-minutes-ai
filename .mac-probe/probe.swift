import CoreAudio
import AVFoundation
import Foundation

setvbuf(stdout, nil, _IOLBF, 0)
func addr(_ s: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
  AudioObjectPropertyAddress(mSelector: s, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}
func u32s(_ o: AudioObjectID, _ s: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> [UInt32] {
  var a = addr(s, scope); var n: UInt32 = 0
  guard AudioObjectGetPropertyDataSize(o, &a, 0, nil, &n) == 0 else { return [] }
  var r = [UInt32](repeating: 0, count: Int(n) / 4)
  AudioObjectGetPropertyData(o, &a, 0, nil, &n, &r); return r
}
func f64(_ o: AudioObjectID, _ s: AudioObjectPropertySelector) -> Double {
  var a = addr(s); var n: UInt32 = 8; var v = 0.0; AudioObjectGetPropertyData(o, &a, 0, nil, &n, &v); return v
}
func str(_ o: AudioObjectID, _ s: AudioObjectPropertySelector) -> String {
  var a = addr(s); var n: UInt32 = 8; var v: Unmanaged<CFString>?
  let e = AudioObjectGetPropertyData(o, &a, 0, nil, &n, &v); return e == 0 ? (v?.takeRetainedValue() as String? ?? "nil") : "err \(e)"
}
let sys = AudioObjectID(kAudioObjectSystemObject)
let t0 = Date()
func log(_ s: String) { print(String(format: "%7.2f ", Date().timeIntervalSince(t0)) + s) }
func list() {
  log("default in \(u32s(sys, kAudioHardwarePropertyDefaultInputDevice)) out \(u32s(sys, kAudioHardwarePropertyDefaultOutputDevice))")
  for d in u32s(sys, kAudioHardwarePropertyDevices) {
    log("device \(d) '\(str(d, kAudioObjectPropertyName))' uid \(str(d, kAudioDevicePropertyDeviceUID)) in \(u32s(d, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput).count) out \(u32s(d, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeOutput).count) rate \(f64(d, kAudioDevicePropertyNominalSampleRate))")
  }
}
let tcc = dlopen("/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC", RTLD_NOW)
typealias Pre = @convention(c) (CFString, CFDictionary?) -> Int32
let pre = unsafeBitCast(dlsym(tcc, "TCCAccessPreflight"), to: Pre.self)
func perms(_ w: String) { log("\(w): preflight audio \(pre("kTCCServiceAudioCapture" as CFString, nil)) mic \(pre("kTCCServiceMicrophone" as CFString, nil)) screen \(pre("kTCCServiceScreenCapture" as CFString, nil)) av \(AVCaptureDevice.authorizationStatus(for: .audio).rawValue)") }
perms("start"); list()
log("processes")
for p in u32s(sys, kAudioHardwarePropertyProcessObjectList) {
  log("  \(p) pid \(u32s(p, kAudioProcessPropertyPID)) \(str(p, kAudioProcessPropertyBundleID)) out \(u32s(p, kAudioProcessPropertyIsRunningOutput))")
}

final class Meter { let lock = NSLock(); var calls = 0, frames = 0, peak: Float = 0, sum = 0.0, first = "", lastSample = -1.0, jumps = 0, lead = 0.0
  func add(_ l: UnsafePointer<AudioBufferList>, _ now: UnsafePointer<AudioTimeStamp>, _ t: UnsafePointer<AudioTimeStamp>) {
    lock.lock(); defer { lock.unlock() }
    let b = l.pointee.mBuffers; let ch = max(1, Int(b.mNumberChannels)); let n = Int(b.mDataByteSize) / 4
    if calls == 0 { first = "buffers \(l.pointee.mNumberBuffers) ch \(b.mNumberChannels) bytes \(b.mDataByteSize) data \(b.mData != nil) flags \(t.pointee.mFlags.rawValue)" }
    calls += 1; frames += n / ch
    if lastSample >= 0 && t.pointee.mSampleTime != lastSample { jumps += 1 }
    lastSample = t.pointee.mSampleTime + Double(n / ch)
    var tb = mach_timebase_info(); mach_timebase_info(&tb)
    lead = (Double(mach_absolute_time()) - Double(t.pointee.mHostTime)) * Double(tb.numer) / Double(tb.denom) / 1e6
    if let d = b.mData?.assumingMemoryBound(to: Float.self) { for i in 0..<n { peak = max(peak, abs(d[i])); sum += Double(d[i] * d[i]) } }
  }
  func take() -> String { lock.lock(); defer { lock.unlock(); calls = 0; frames = 0; peak = 0; sum = 0; jumps = 0 }
    return "calls \(calls) frames \(frames) peak \(peak) rms \(frames > 0 ? (sum / Double(frames)).squareRoot() : 0) jumps \(jumps) age \(String(format: "%.1f", lead)) ms; \(first)" } }

func asbd(_ o: AudioObjectID, _ s: AudioObjectPropertySelector) -> String {
  var a = addr(s); var f = AudioStreamBasicDescription(); var n = UInt32(MemoryLayout.size(ofValue: f)); let e = AudioObjectGetPropertyData(o, &a, 0, nil, &n, &f)
  return "e\(e) \(f.mSampleRate) Hz \(f.mChannelsPerFrame) ch \(f.mBitsPerChannel) bit flags \(f.mFormatFlags)" }

let q = DispatchQueue(label: "io")
func record(_ dev: AudioObjectID, _ m: Meter) -> AudioDeviceIOProcID? {
  var p: AudioDeviceIOProcID?
  log("create ioproc: \(AudioDeviceCreateIOProcIDWithBlock(&p, dev, q) { now, i, t, _, _ in m.add(i, now, t) })")
  log("start: \(AudioDeviceStart(dev, p))"); return p }

func tone(_ dev: AudioObjectID, _ gain: Float) -> () -> Void {
  var p: AudioDeviceIOProcID?; var ph = 0.0; let rate = f64(dev, kAudioDevicePropertyNominalSampleRate)
  AudioDeviceCreateIOProcIDWithBlock(&p, dev, DispatchQueue(label: "tone")) { _, _, _, o, _ in
    let b = o.pointee.mBuffers; let ch = Int(b.mNumberChannels); let d = b.mData!.assumingMemoryBound(to: Float.self)
    for i in 0..<Int(b.mDataByteSize) / 4 / ch { for c in 0..<ch { d[i * ch + c] = c < 2 ? gain * Float(sin(ph)) : 0 }; ph += 2 * .pi * 440 / rate } }
  log("tone on \(dev): \(AudioDeviceStart(dev, p))")
  return { AudioDeviceStop(dev, p); AudioDeviceDestroyIOProcID(dev, p!); log("tone off") } }

func tapDescription(_ t: AudioObjectID) -> String {
  var a = addr(kAudioTapPropertyDescription); var n: UInt32 = 8; var v: Unmanaged<CATapDescription>?
  let e = AudioObjectGetPropertyData(t, &a, 0, nil, &n, &v); if e != 0 { return "get err \(e)" }
  let d = v!.takeRetainedValue(); var r = Unmanaged.passUnretained(d); return "set \(AudioObjectSetPropertyData(t, &a, 0, nil, 8, &r)) \(d.processes)" }

func makeTap(_ d: CATapDescription, _ label: String) -> (AudioObjectID, AudioObjectID) {
  d.isPrivate = true; d.name = label; var t = AudioObjectID(0)
  log("[\(label)] create tap: \(AudioHardwareCreateProcessTap(d, &t)) id \(t) format \(asbd(t, kAudioTapPropertyFormat))")
  var g = AudioObjectID(0)
  let c: [String: Any] = [kAudioAggregateDeviceNameKey: label, kAudioAggregateDeviceUIDKey: UUID().uuidString, kAudioAggregateDeviceIsPrivateKey: true, kAudioAggregateDeviceTapAutoStartKey: false,
    kAudioAggregateDeviceTapListKey: [[kAudioSubTapUIDKey: d.uuid.uuidString, kAudioSubTapDriftCompensationKey: true]]]
  log("[\(label)] create aggregate: \(AudioHardwareCreateAggregateDevice(c as CFDictionary, &g)) id \(g) rate \(f64(g, kAudioDevicePropertyNominalSampleRate)) in streams \(u32s(g, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput).count)")
  return (t, g) }
func wait(_ s: Double) { Thread.sleep(forTimeInterval: s) }

let out = u32s(sys, kAudioHardwarePropertyDefaultOutputDevice).first ?? 0
if CommandLine.arguments.contains("tone") { let off = tone(out, 0.25); wait(Double(CommandLine.arguments.last!)!); off(); exit(0) }
if #available(macOS 14.2, *) {
  let m = Meter()
  let (t, g) = makeTap(CATapDescription(monoGlobalTapButExcludeProcesses: []), "global")
  let p = record(g, m); perms("after start"); log("probe: \(tapDescription(t))")
  wait(2); log("silence: \(m.take())")
  let off = tone(out, 0.25); wait(2); log("tone: \(m.take())"); off(); wait(2); log("silence again: \(m.take())")
  let me = u32s(sys, kAudioHardwarePropertyProcessObjectList).filter { u32s($0, kAudioProcessPropertyPID) == [UInt32(getpid())] }
  log("own process object \(me)")
  let m2 = Meter(); let (t2, g2) = makeTap(CATapDescription(monoMixdownOfProcesses: []), "app"); let p2 = record(g2, m2)
  wait(1); log("app tap, nothing in it: \(m2.take())")
  let off2 = tone(out, 0.25); wait(1); log("app tap, still nothing in it: \(m2.take())")
  var a = addr(kAudioTapPropertyDescription); var n: UInt32 = 8; var v: Unmanaged<CATapDescription>?
  AudioObjectGetPropertyData(t2, &a, 0, nil, &n, &v)
  if let d = v?.takeRetainedValue() { d.processes = me; var r = Unmanaged.passUnretained(d); log("add process: \(AudioObjectSetPropertyData(t2, &a, 0, nil, 8, &r))") }
  wait(0.3); _ = m2.take(); wait(1); log("app tap, process added: \(m2.take())")
  let others = u32s(sys, kAudioHardwarePropertyDevices).filter { $0 != out && $0 != g && $0 != g2 && !u32s($0, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeOutput).isEmpty }
  if var o = others.first { var da = addr(kAudioHardwarePropertyDefaultOutputDevice)
    _ = m.take(); log("default output to \(o): \(AudioObjectSetPropertyData(sys, &da, 0, nil, 4, &o))")
    wait(1.5); log("old device still plays: global \(m.take()) app \(m2.take()) rate \(f64(g, kAudioDevicePropertyNominalSampleRate)) \(asbd(t, kAudioTapPropertyFormat))")
    off2(); let off3 = tone(o, 0.25); wait(1.5); log("new device plays: global \(m.take()) app \(m2.take()) rate \(f64(g, kAudioDevicePropertyNominalSampleRate))")
    for r in [44100.0, 48000.0] { var ra = addr(kAudioDevicePropertyNominalSampleRate); var rr = r; log("device rate \(r): \(AudioObjectSetPropertyData(o, &ra, 0, nil, 8, &rr))")
      wait(1); _ = m.take(); wait(1); log("  global \(m.take()) rate \(f64(g, kAudioDevicePropertyNominalSampleRate)) tap \(asbd(t, kAudioTapPropertyFormat)) alive \(u32s(g, kAudioDevicePropertyDeviceIsAlive))") }
    off3() } else { off2() }
  for (d, pp, tt) in [(g, p, t), (g2, p2, t2)] { log("stop \(AudioDeviceStop(d, pp)) \(AudioDeviceDestroyIOProcID(d, pp!)) \(AudioHardwareDestroyAggregateDevice(d)) \(AudioHardwareDestroyProcessTap(tt))") }
}
let inp = u32s(sys, kAudioHardwarePropertyDefaultInputDevice).first ?? 0
if inp != 0 { let m = Meter(); let p = record(inp, m); wait(1.5); log("microphone: \(m.take())"); AudioDeviceStop(inp, p) }
perms("end")
