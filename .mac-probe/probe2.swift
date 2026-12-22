import CoreAudio
import Foundation
setvbuf(stdout, nil, _IOLBF, 0)
func addr(_ s: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress { AudioObjectPropertyAddress(mSelector: s, mScope: scope, mElement: kAudioObjectPropertyElementMain) }
func u32s(_ o: AudioObjectID, _ s: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> [UInt32] {
  var a = addr(s, scope); var n: UInt32 = 0; guard AudioObjectGetPropertyDataSize(o, &a, 0, nil, &n) == 0 else { return [] }
  var r = [UInt32](repeating: 0, count: Int(n) / 4); AudioObjectGetPropertyData(o, &a, 0, nil, &n, &r); return r }
func str(_ o: AudioObjectID, _ s: AudioObjectPropertySelector) -> String { var a = addr(s); var n: UInt32 = 8; var v: Unmanaged<CFString>?; AudioObjectGetPropertyData(o, &a, 0, nil, &n, &v); return v?.takeRetainedValue() as String? ?? "" }
let sys = AudioObjectID(kAudioObjectSystemObject)
func set<T>(_ o: AudioObjectID, _ s: AudioObjectPropertySelector, _ v: T) -> OSStatus { var a = addr(s); var v = v; return AudioObjectSetPropertyData(o, &a, 0, nil, UInt32(MemoryLayout<T>.size), &v) }
func device(_ uid: String) -> AudioObjectID { u32s(sys, kAudioHardwarePropertyDevices).first { str($0, kAudioDevicePropertyDeviceUID) == uid }! }
func ns(_ t: UInt64) -> Double { Double(AudioConvertHostTimeToNanos(t)) / 1e6 }
func run(_ dev: AudioObjectID, _ d: CATapDescription, drift: Bool, buffer: UInt32, main: Bool, _ label: String) {
  d.isPrivate = true; var t = AudioObjectID(0); var g = AudioObjectID(0)
  guard AudioHardwareCreateProcessTap(d, &t) == 0 else { print("no tap"); return }
  var c: [String: Any] = [kAudioAggregateDeviceNameKey: "p", kAudioAggregateDeviceUIDKey: UUID().uuidString, kAudioAggregateDeviceIsPrivateKey: true, kAudioAggregateDeviceTapAutoStartKey: false,
    kAudioAggregateDeviceTapListKey: [[kAudioSubTapUIDKey: d.uuid.uuidString, kAudioSubTapDriftCompensationKey: drift]]]
  if main { c[kAudioAggregateDeviceMainSubDeviceKey] = str(dev, kAudioDevicePropertyDeviceUID); c[kAudioAggregateDeviceSubDeviceListKey] = [[kAudioSubDeviceUIDKey: str(dev, kAudioDevicePropertyDeviceUID)]] }
  let e = AudioHardwareCreateAggregateDevice(c as CFDictionary, &g)
  _ = set(g, kAudioDevicePropertyBufferFrameSize, buffer)
  let lock = NSLock(); var onset = 0.0, played = 0.0, peak: Float = 0, sizes = Set<UInt32>(), chans = Set<UInt32>(), jump = 0.0, last = -1.0, lists = Set<UInt32>()
  var p: AudioDeviceIOProcID?, q: AudioDeviceIOProcID?
  AudioDeviceCreateIOProcIDWithBlock(&p, g, DispatchQueue(label: "in")) { _, i, ts, _, _ in lock.lock(); defer { lock.unlock() }
    let l = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: i)); lists.insert(UInt32(l.count)); let b = l[l.count - 1]; let ch = Int(b.mNumberChannels); let n = Int(b.mDataByteSize) / 4 / ch
    sizes.insert(UInt32(n)); chans.insert(b.mNumberChannels); let start = ns(ts.pointee.mHostTime)
    if last >= 0 { jump = max(jump, abs(start - last)) }; last = start + Double(n) / 48
    let f = b.mData!.assumingMemoryBound(to: Float.self)
    for k in 0..<n { let v = abs(f[k * ch]); peak = max(peak, v); if v > 0.005 && onset == 0 { onset = start + Double(k) / 48 } } }
  AudioDeviceStart(g, p); Thread.sleep(forTimeInterval: 0.6)
  var ph = 0
  AudioDeviceCreateIOProcIDWithBlock(&q, dev, DispatchQueue(label: "out")) { _, _, _, o, ts in let b = o.pointee.mBuffers; let ch = Int(b.mNumberChannels); let f = b.mData!.assumingMemoryBound(to: Float.self)
    if ph == 0 { played = ns(ts.pointee.mHostTime) }
    for k in 0..<Int(b.mDataByteSize) / 4 / ch { for x in 0..<min(2, ch) { f[k * ch + x] = 0.25 * Float(cos(Double(ph) * 2 * .pi * 440 / 48000)) }; ph += 1 } }
  AudioDeviceStart(dev, q); Thread.sleep(forTimeInterval: 0.6); AudioDeviceStop(dev, q); AudioDeviceDestroyIOProcID(dev, q!)
  let inS = kAudioObjectPropertyScopeInput; let st = u32s(g, kAudioDevicePropertyStreams, inS)
  lock.lock(); print("\(label) err \(e): onset \(String(format: "%+.2f", onset - played)) ms peak \(peak) frames \(sizes) channels \(chans) buffers \(lists) worst jitter \(String(format: "%.3f", jump)) ms; latency \(u32s(g, kAudioDevicePropertyLatency, inS)) safety \(u32s(g, kAudioDevicePropertySafetyOffset, inS)) stream \(st.map { u32s($0, kAudioStreamPropertyLatency) })"); lock.unlock()
  AudioDeviceStop(g, p); AudioDeviceDestroyIOProcID(g, p!); AudioHardwareDestroyAggregateDevice(g); AudioHardwareDestroyProcessTap(t) }
for uid in ["BlackHole2ch_UID", "BlackHole16ch_UID", "AVIODevice 2"] { let dev = device(uid); print("\(uid): \(set(sys, kAudioHardwarePropertyDefaultOutputDevice, dev))"); Thread.sleep(forTimeInterval: 0.5)
  for mono in [true, false] { let make = { mono ? CATapDescription(monoGlobalTapButExcludeProcesses: []) : CATapDescription(stereoGlobalTapButExcludeProcesses: []) }
    run(dev, make(), drift: true, buffer: 512, main: false, mono ? "mono" : "stereo") }
  run(dev, CATapDescription(stereoGlobalTapButExcludeProcesses: []), drift: false, buffer: 512, main: false, "stereo, no drift correction")
  run(dev, CATapDescription(stereoGlobalTapButExcludeProcesses: []), drift: true, buffer: 128, main: false, "stereo, buffer 128")
  run(dev, CATapDescription(stereoGlobalTapButExcludeProcesses: []), drift: true, buffer: 512, main: true, "stereo, with the output device") }
