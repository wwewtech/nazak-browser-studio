"""Live test: the generated stealth shield must apply AND must not break the
page (round 10 anti-detect audit, findings A-01..A-03).

The audit found that several shield sections were installed but THREW at
runtime:

* A-01 — ``Intl.DateTimeFormat().resolvedOptions()`` raised
  "ReferenceError: targetTimezone is not defined" (the constant was declared
  inside another section's try-block), so EVERY Intl call on the page broke;
* A-02 — ``Intl.NumberFormat.supportedLocalesOf`` was "not a function"
  (the constructor replacement dropped the static side);
* A-03 — the speechSynthesis voice pool was never installed (assigning to the
  getter-only ``SpeechSynthesisVoice.prototype.name`` threw and aborted the
  whole section), so the page kept the HOST's voices.

A broken hook is worse than no hook: the site sees a sabotaged API and a
detector sees the same. This test runs the REAL product path (the product
launches Chrome and injects the shield over CDP) and asserts that every
shielded API answers with the PROFILE's values and never throws.

Requires a real Chrome/Chromium on the host. Skipped by default:
    pytest -m live tests/live/test_antidetect_shield_live.py
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from nazak.core.browser_launcher import BrowserLauncher, find_chrome_executable
from nazak.core.fingerprint_generator import generate_random_fingerprint
from nazak.models.profile import BrowserProfile, GoogleSettings

pytest.importorskip("rebrowser_playwright")

# A-151: shared/service worker scripts served by the audit page.  Both report
# the same navigator surface as a dedicated Worker: profile values, and NO
# Window-only members (webdriver/vendor/maxTouchPoints, A-150).
SHARED_WORKER_JS = r"""
self.onconnect = function (event) {
  var port = event.ports[0];
  port.postMessage({
    hc: String(navigator.hardwareConcurrency),
    dm: String(navigator.deviceMemory),
    lang: String(navigator.language),
    tz: String(new Date().getTimezoneOffset()),
    ua: navigator.userAgent,
    navOwn: Object.getOwnPropertyNames(Object.getPrototypeOf(navigator)),
    inX: {
      webdriver: 'webdriver' in navigator,
      vendor: 'vendor' in navigator,
      maxTouchPoints: 'maxTouchPoints' in navigator,
      platform: 'platform' in navigator
    },
    vals: { webdriver: String(navigator.webdriver), vendor: String(navigator.vendor) }
  });
};
"""

SERVICE_WORKER_JS = r"""
// A-151: capture the navigator surface AT PARSE TIME (top-level script) so a
// late shield would be caught — the worker's own code sees these values
// before any message handler runs.
var __parseCaptured = {
  hc: String(navigator.hardwareConcurrency),
  dm: String(navigator.deviceMemory),
  lang: String(navigator.language),
  tz: String(new Date().getTimezoneOffset()),
  ua: navigator.userAgent,
  webdriver: String(navigator.webdriver),
  vendor: String(navigator.vendor),
  maxTouchPoints: String(navigator.maxTouchPoints)
};
self.addEventListener('install', function (e) { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener('message', function (event) {
  var out = {
    hc: String(navigator.hardwareConcurrency),
    dm: String(navigator.deviceMemory),
    lang: String(navigator.language),
    tz: String(new Date().getTimezoneOffset()),
    ua: navigator.userAgent,
    parseCaptured: __parseCaptured,
    navOwn: Object.getOwnPropertyNames(Object.getPrototypeOf(navigator)),
    inX: {
      webdriver: 'webdriver' in navigator,
      vendor: 'vendor' in navigator,
      maxTouchPoints: 'maxTouchPoints' in navigator,
      platform: 'platform' in navigator
    },
    vals: { webdriver: String(navigator.webdriver), vendor: String(navigator.vendor) }
  };
  if (event.ports && event.ports[0]) event.ports[0].postMessage(out);
});
"""

# A-152: cross-origin iframe (OOPIF) pages.  The frame page captures the
# navigator surface AT PARSE TIME (an inline head script) so the test proves
# the shield was already installed when the frame's own script ran, not only
# that getters work later through Playwright.
OOPIF_FRAME_PAGE = """<!doctype html><html><head><script>
window.__captured = {
  hc: String(navigator.hardwareConcurrency),
  dm: String(navigator.deviceMemory),
  lang: String(navigator.language),
  ua: navigator.userAgent,
  tz: String(new Date().getTimezoneOffset()),
  webdriver: String(navigator.webdriver),
  vendor: String(navigator.vendor),
  maxTouchPoints: String(navigator.maxTouchPoints),
  uaPlatform: navigator.userAgentData ? navigator.userAgentData.platform : 'none'
};
</script></head><body>frame</body></html>"""

OOPIF_FRAME_PROBE = r"""() => {
  const n = navigator;
  return {
    captured: window.__captured || null,
    live: {
      hc: String(n.hardwareConcurrency),
      dm: String(n.deviceMemory),
      lang: String(n.language),
      ua: n.userAgent,
      tz: String(new Date().getTimezoneOffset()),
      webdriver: String(n.webdriver),
      vendor: String(n.vendor),
      maxTouchPoints: String(n.maxTouchPoints),
      uaPlatform: n.userAgentData ? n.userAgentData.platform : 'none'
    }
  };
}"""

PROBE = r"""() => {
  const out = {};
  const t = (n, fn) => { try { out[n] = 'OK ' + String(fn()); } catch (e) { out[n] = 'THROWS ' + e.name + ': ' + e.message; } };
  const nativeFunctionShape = (fn) => {
    let constructible = true;
    try { new fn(); } catch (e) { constructible = false; }
    return 'keys=' + Object.getOwnPropertyNames(fn).join(',') +
      ' name=' + fn.name + ' length=' + fn.length +
      ' constructible=' + constructible + ' native=' + /\{\s*\[native code\]\s*\}/.test(String(fn));
  };
  t('intl_dtf_tz', () => Intl.DateTimeFormat().resolvedOptions().timeZone);
  t('intl_dtf_locale', () => Intl.DateTimeFormat().resolvedOptions().locale);
  t('intl_nf_static', () => Intl.NumberFormat.supportedLocalesOf(['en-US']).join(','));
  t('intl_dtf_static', () => Intl.DateTimeFormat.supportedLocalesOf(['en-US']).join(','));
  t('intl_nf_format', () => new Intl.NumberFormat('en-US').format(1234.5));
  t('intl_nf_constructor_shape', () => nativeFunctionShape(Intl.NumberFormat));
  t('intl_dtf_constructor_shape', () => nativeFunctionShape(Intl.DateTimeFormat));
  t('intl_nf_static_shape', () => nativeFunctionShape(Intl.NumberFormat.supportedLocalesOf));
  t('intl_dtf_static_shape', () => nativeFunctionShape(Intl.DateTimeFormat.supportedLocalesOf));
  t('intl_nf_own', () => Object.getOwnPropertyNames(Intl.NumberFormat).join(','));
  t('intl_nf_without_new', () => Intl.NumberFormat('en-US').format(1234.5));
  t('intl_relative', () => new Intl.RelativeTimeFormat('en-US', {numeric:'auto'}).format(-1, 'day'));
  t('toLocaleString', () => (1234.5).toLocaleString());
  t('tz_offset', () => new Date().getTimezoneOffset());
  t('canvas_hash_1', () => { const c=document.createElement('canvas'); c.width=300;c.height=80; const x=c.getContext('2d'); x.textBaseline='top'; x.font='14px Arial'; x.fillStyle='#f60'; x.fillRect(125,1,62,20); x.fillStyle='#069'; x.font='11pt Arial'; x.fillText('probe',2,15); return c.toDataURL(); });
  t('canvas_hash_2', () => { const c=document.createElement('canvas'); c.width=300;c.height=80; const x=c.getContext('2d'); x.textBaseline='top'; x.font='14px Arial'; x.fillStyle='#f60'; x.fillRect(125,1,62,20); x.fillStyle='#069'; x.font='11pt Arial'; x.fillText('probe',2,15); return c.toDataURL(); });
  t('measure_1', () => { const c=document.createElement('canvas').getContext('2d'); c.font='16px Arial'; return c.measureText('probe').width; });
  t('measure_2', () => { const c=document.createElement('canvas').getContext('2d'); c.font='16px Arial'; return c.measureText('probe').width; });
  t('measure_3', () => { const c=document.createElement('canvas').getContext('2d'); c.font='16px Arial'; return c.measureText('probe').width; });
  // A-22: a main canvas and an OffscreenCanvas with the SAME content must
  // produce the SAME pixels (a plain Chrome: 0 differing bytes).
  t('canvas_offscreen_match', () => {
    const draw = (ctx) => { ctx.textBaseline='top'; ctx.font='14px Arial'; ctx.fillStyle='#f60'; ctx.fillRect(125,1,62,20); ctx.fillStyle='#069'; ctx.font='11pt Arial'; ctx.fillText('probe',2,15); };
    const oc = new OffscreenCanvas(300, 80); draw(oc.getContext('2d'));
    const c = document.createElement('canvas'); c.width=300; c.height=80; draw(c.getContext('2d'));
    const a = oc.getContext('2d').getImageData(0,0,300,80).data;
    const b = c.getContext('2d').getImageData(0,0,300,80).data;
    let diff = 0;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) diff++;
    return 'diff=' + diff;
  });
  t('audio_render', async () => { const ctx=new OfflineAudioContext(1,44100,44100); const o=ctx.createOscillator(); o.connect(ctx.destination); o.start(); const b=await ctx.startRendering(); return 'len=' + b.length + ' ch=' + b.numberOfChannels; });
  t('audio_channelData', async () => { const ctx=new OfflineAudioContext(1,44100,44100); const o=ctx.createOscillator(); o.connect(ctx.destination); o.start(); const b=await ctx.startRendering(); const d=b.getChannelData(0); return 'len=' + d.length; });
  t('audio_sample_getter_shape', () => nativeFunctionShape(Object.getOwnPropertyDescriptor(BaseAudioContext.prototype, 'sampleRate').get));
  t('audio_channels_getter_shape', () => nativeFunctionShape(Object.getOwnPropertyDescriptor(AudioBuffer.prototype, 'numberOfChannels').get));
  // A-34: the native pattern — the FIRST read returns [] and the voices
  // arrive asynchronously through the voiceschanged event (the MDN recipe a
  // page follows). The probe therefore attaches the listener first.
  const __voicesArrived = new Promise((resolve) => {
    speechSynthesis.addEventListener('voiceschanged', () => resolve(speechSynthesis.getVoices()), {once: true});
  });
  t('voices_first', () => speechSynthesis.getVoices().length);
  t('voices_event_fired', () => 'pending');
  const __voiceData = (async () => {
    const timer = new Promise((r) => setTimeout(() => r(null), 3000));
    const v = await Promise.race([__voicesArrived, timer]);
    return v;
  })();
  // A-28: the voice objects must have the native shape (no own properties)
  t('voice_shape', () => {
    const v = __voiceData.then ? null : null;
    return 'deferred';
  });
  t('plugins', () => navigator.plugins.length);
  t('mimeTypes', () => navigator.mimeTypes.length);
  t('plugins_shape', () => 'proto=' + Object.getPrototypeOf(navigator.plugins).constructor.name +
    ' own=' + (Object.getOwnPropertyNames(navigator.plugins).join(',') || '(none)') +
    ' item=' + nativeFunctionShape(navigator.plugins.item) +
    ' namedItem=' + nativeFunctionShape(navigator.plugins.namedItem) +
    ' refresh=' + nativeFunctionShape(navigator.plugins.refresh));
  t('plugin0_shape', () => 'proto=' + Object.getPrototypeOf(navigator.plugins[0]).constructor.name +
    ' own=' + (Object.getOwnPropertyNames(navigator.plugins[0]).join(',') || '(none)') +
    ' item=' + nativeFunctionShape(navigator.plugins[0].item));
  t('mimetypes_shape', () => 'proto=' + Object.getPrototypeOf(navigator.mimeTypes).constructor.name +
    ' own=' + (Object.getOwnPropertyNames(navigator.mimeTypes).join(',') || '(none)') +
    ' item=' + nativeFunctionShape(navigator.mimeTypes.item));
  t('mimetype0_shape', () => 'proto=' + Object.getPrototypeOf(navigator.mimeTypes[0]).constructor.name +
    ' own=' + (Object.getOwnPropertyNames(navigator.mimeTypes[0]).join(',') || '(none)'));
  t('plugins_prototype_methods', () => Object.getOwnPropertyNames(PluginArray.prototype).join(','));
  t('plugin_prototype_accessors', () => Object.getOwnPropertyNames(Plugin.prototype).join(','));
  t('mimetype_prototype_accessors', () => Object.getOwnPropertyNames(MimeType.prototype).join(','));
  t('plugins_intermediate_layer', () => Object.getPrototypeOf(navigator.plugins) !== PluginArray.prototype &&
    Object.getPrototypeOf(Object.getPrototypeOf(navigator.plugins)) === PluginArray.prototype);
  // A-149: with native PDF collections available the shield passes the real
  // legacy platform objects through untouched (true). Only a host without the
  // inline PDF viewer falls back to the synthetic intermediate layer (false).
  t('plugins_native_passthrough', () => Object.getPrototypeOf(navigator.plugins) === PluginArray.prototype &&
    Object.getPrototypeOf(navigator.plugins[0]) === Plugin.prototype &&
    Object.getPrototypeOf(navigator.mimeTypes) === MimeTypeArray.prototype &&
    Object.getPrototypeOf(navigator.mimeTypes[0]) === MimeType.prototype);
  t('plugin_identity_consistency', () => navigator.plugins.item(0) === navigator.plugins[0] &&
    navigator.plugins.namedItem('PDF Viewer') === navigator.plugins[0] &&
    navigator.plugins[0].item(1).type === 'text/pdf' &&
    navigator.plugins[0].item(1).enabledPlugin === navigator.plugins[0] &&
    navigator.mimeTypes.item(0) === navigator.mimeTypes['application/pdf'] &&
    navigator.mimeTypes.length === 2 && navigator.mimeTypes[0] !== navigator.mimeTypes[1]);
  // A-149 (plain-Chrome control, Chrome 159 / Chromium 156): legacy platform
  // objects ignore delete/defineProperty on SUPPORTED keys and report
  // propertyIsEnumerable false for them even though they are enumerable.
  t('a149_delete_define', () => {
    const p = navigator.plugins;
    const del = String(delete p['0']) + ':in=' + ('0' in p);
    let dp = '';
    try { Object.defineProperty(p, '0', {value: 'x'}); dp = 'OK'; }
    catch (e) { dp = e.name + '|' + e.message; }
    let rdp = '';
    try { rdp = String(Reflect.defineProperty(p, '0', {value: 'x'})); }
    catch (e) { rdp = 'THROW:' + e.name; }
    const rdel = String(Reflect.deleteProperty(p, '0')) + ':in=' + ('0' in p);
    let strictDel = '';
    try { (function() { 'use strict'; delete p['0']; })(); strictDel = 'OK'; }
    catch (e) { strictDel = e.name; }
    const d0 = Object.getOwnPropertyDescriptor(p, '0');
    return [del, dp, rdp, rdel, strictDel,
      d0.writable, d0.enumerable, d0.configurable].join(' / ');
  });
  t('a149_pie_keys', () => [
    navigator.plugins.propertyIsEnumerable('0'),
    navigator.plugins.propertyIsEnumerable('PDF Viewer'),
    navigator.mimeTypes.propertyIsEnumerable('0'),
    Object.keys(navigator.plugins).join(','),
    Object.keys(navigator.mimeTypes).join(','),
    Object.keys(navigator.plugins[0]).join(','),
    Object.getOwnPropertyNames(navigator.plugins).length,
    Object.getOwnPropertyNames(navigator.plugins[0]).join(',')
  ].join(' / '));
  t('a149_plugin_mime_identity', () => {
    // Native Plugin.item()/namedItem() construct a FRESH MimeType wrapper on
    // each call; the wrapper still answers enabledPlugin === the Plugin.
    const p0 = navigator.plugins[0];
    const fresh = p0.item(0);
    const named = p0['application/pdf'];
    const top = navigator.mimeTypes[0];
    return [fresh !== p0.item(0), fresh !== named, fresh !== top,
      fresh.enabledPlugin === p0, named.enabledPlugin === p0,
      top.enabledPlugin === p0, fresh.type, named.type, top.type].join(' / ');
  });
  t('webdriver', () => navigator.webdriver);
  // A-13: the WORKER scope must be shielded too. The probe below is async
  // (a worker answers through a message event), so it is collected with a
  // separate promise and merged at the end.
  const __workerProbe = (src) => new Promise((resolve) => {
    const w = new Worker(URL.createObjectURL(new Blob([src], {type:'text/javascript'})));
    const tm = setTimeout(() => { try { w.terminate(); } catch (e) {} resolve('TIMEOUT'); }, 4000);
    w.onmessage = (e) => { clearTimeout(tm); try { w.terminate(); } catch (x) {} resolve(String(e.data)); };
    w.onerror = () => { clearTimeout(tm); resolve('ERR'); };
  });
  t('cores', () => navigator.hardwareConcurrency);
  t('screen', () => screen.width + 'x' + screen.height);
  t('geometry', () => {
    const s = { w: screen.availWidth, h: screen.availHeight, l: screen.availLeft, t: screen.availTop };
    const w = { x: window.screenX, y: window.screenY, ow: window.outerWidth, oh: window.outerHeight,
                iw: window.innerWidth, ih: window.innerHeight, dpr: window.devicePixelRatio };
    const bad = [];
    if (w.ow > s.w) bad.push('outerWidth>availWidth');
    if (w.oh > s.h) bad.push('outerHeight>availHeight');
    if (w.iw > w.ow) bad.push('innerWidth>outerWidth');
    if (w.x + w.ow > s.w + s.l) bad.push('off-right');
    if (w.y + w.oh > s.h + s.t) bad.push('off-bottom');
    if (w.dpr <= 0) bad.push('dpr<=0');
    return 'bad=' + (bad.join(',') || 'none') + ' dpr=' + w.dpr +
           ' outer=' + w.ow + 'x' + w.oh + ' avail=' + s.w + 'x' + s.h;
  });
  t('languages', () => navigator.languages.join(','));
  t('webgl_vendor', () => { const c=document.createElement('canvas'); const g=c.getContext('webgl'); if (!g) return 'no-ctx';
      g.getExtension('WEBGL_debug_renderer_info'); return g.getParameter(37445); });
  t('webgl_renderer', () => { const c=document.createElement('canvas'); const g=c.getContext('webgl'); if (!g) return 'no-ctx';
      g.getExtension('WEBGL_debug_renderer_info'); return g.getParameter(37446); });
  // A-17: the aliased ranges are PAIRS and come back as Float32Array
  t('webgl_aliased', () => {
    const c = document.createElement('canvas').getContext('webgl');
    if (!c) return 'no-ctx';
    const p = c.getParameter(33901), l = c.getParameter(33902);
    return 'point=' + (p && p.constructor ? p.constructor.name : typeof p) +
           ' line=' + (l && l.constructor ? l.constructor.name : typeof l) +
           ' lineValues=' + (l ? Array.from(l).join('/') : 'n/a');
  });
  // A-18: the Client Hints platform is the OS NAME, and the uaData object is
  // a real UAData instance.
  t('ch_platform', () => navigator.userAgentData ? navigator.userAgentData.platform : 'none');
  t('ch_proto', () => navigator.userAgentData ? Object.getOwnPropertyNames(Object.getPrototypeOf(navigator.userAgentData)).join(',') : 'none');
  // A-54: a real NavigatorUAData instance has no own properties. Values and
  // methods are Web IDL accessors/functions on its prototype chain.
  t('ch_own_props', () => Object.getOwnPropertyNames(navigator.userAgentData).join(',') || '(none)');
  t('ch_layer_descriptors', () => {
    const layer = Object.getPrototypeOf(navigator.userAgentData);
    return ['brands', 'mobile', 'platform', 'getHighEntropyValues', 'toJSON'].map((name) => {
      const descriptor = Object.getOwnPropertyDescriptor(layer, name);
      return name + '=' + (descriptor ? (descriptor.get ? 'getter' : typeof descriptor.value) : 'missing');
    }).join(',');
  });
  t('ch_native_proto_chain', () => {
    let current = navigator.userAgentData;
    while (current) {
      if (current === NavigatorUAData.prototype) return true;
      current = Object.getPrototypeOf(current);
    }
    return false;
  });
  // A-46: a hand-written function only LOOKS native through String(fn).  It
  // still has an own prototype and can be constructed; native Web API methods
  // have neither property.  Proxy-over-native keeps the original shape.
  t('ch_high_entropy_shape', () => nativeFunctionShape(navigator.userAgentData.getHighEntropyValues));
  t('ch_tojson_shape', () => nativeFunctionShape(navigator.userAgentData.toJSON));
  t('performance_now_shape', () => nativeFunctionShape(performance.now));
  t('performance_now_owner', () => Object.prototype.hasOwnProperty.call(performance, 'now') +
    '/' + (Performance.prototype.now === performance.now));
  t('performance_now_monotonic', () => {
    let monotonic = true;
    let previous = performance.now();
    for (let i = 0; i < 1000; i++) {
      const current = performance.now();
      if (current < previous) monotonic = false;
      previous = current;
    }
    return monotonic;
  });
  t('ch_tojson_bad_receiver', () => {
    try {
      navigator.userAgentData.toJSON.call({});
      return 'NO ERROR';
    } catch (error) {
      return error.name + ': ' + error.message;
    }
  });
  // A-24: the UNMASKED_* parameters answer null until the extension is
  // requested (the native semantics), on BOTH the WebGL1 and WebGL2 context.
  t('webgl_unmasked_before', () => {
    const c1 = document.createElement('canvas'); const g1 = c1.getContext('webgl');
    const c2 = document.createElement('canvas'); const g2 = c2.getContext('webgl2');
    if (!g1 || !g2) return 'no-ctx';
    return 'webgl1=' + String(g1.getParameter(37445)) + ' webgl2=' + String(g2.getParameter(37445));
  });
  t('webgl_unmasked_after', () => {
    const c1 = document.createElement('canvas'); const g1 = c1.getContext('webgl');
    const c2 = document.createElement('canvas'); const g2 = c2.getContext('webgl2');
    if (!g1 || !g2) return 'no-ctx';
    g1.getExtension('WEBGL_debug_renderer_info');
    g2.getExtension('WEBGL_debug_renderer_info');
    return 'webgl1=' + String(g1.getParameter(37445)) + ' webgl2=' + String(g2.getParameter(37445));
  });
  t('webgl_ext_shape', () => {
    const c1 = document.createElement('canvas'); const g1 = c1.getContext('webgl');
    if (!g1) return 'no-ctx';
    const ext = g1.getExtension('WEBGL_debug_renderer_info');
    return ext ? ('getParameter=' + typeof ext.getParameter) : 'no-ext';
  });
  // A-14/A-15: the shield must leave NO trace of its own on the globals.
  // A-44: stack hooks must not leak global state or change V8's custom
  // prepareStackTrace result type.  The frame list is compared with a plain
  // Chrome control in the audit; here it must be a CallSite[] without traps.
  t('stack_limit_initial', () => Error.stackTraceLimit);
  t('stack_limit_getter_delta', () => {
    const before = Error.stackTraceLimit;
    void navigator.hardwareConcurrency;
    return Error.stackTraceLimit - before;
  });
  t('stack_limit_error_delta', () => {
    const before = Error.stackTraceLimit;
    try { Function.prototype.toString.call(null); } catch (e) {}
    return Error.stackTraceLimit - before;
  });
  t('custom_stack_shape', () => {
    const previous = Error.prepareStackTrace;
    Error.prepareStackTrace = (error, frames) => frames;
    try {
      Function.prototype.toString.call(null);
    } catch (e) {
      return 'array=' + Array.isArray(e.stack) + ' traps=' +
        e.stack.filter((f) => /newHandler|Object\.apply/.test(String(f))).length;
    } finally {
      Error.prepareStackTrace = previous;
    }
  });
  t('nav_own_props', () => Object.getOwnPropertyNames(navigator).join(',') || '(none)');
  t('win_dunder_own', () => Object.getOwnPropertyNames(window).filter(n => /^__/.test(n)).join(',') || '(none)');
  t('win_dunder_keys', () => Object.keys(window).filter(n => /^__/.test(n)).join(',') || '(none)');
  t('md_own_props', () => navigator.mediaDevices ? (Object.getOwnPropertyNames(navigator.mediaDevices).join(',') || '(none)') : 'no-mediaDevices');
  t('speech_own_props', () => window.speechSynthesis ? (Object.getOwnPropertyNames(window.speechSynthesis).join(',') || '(none)') : 'no-speechSynthesis');
  // A-27: the @font-face aliases must not be visible in the FontFaceSet
  t('fontset', () => {
    const faces = [];
    try { document.fonts.forEach((f) => faces.push(f.family)); } catch (e) { faces.push('ERR'); }
    return 'size=' + document.fonts.size + ' faces=' + (faces.join(',') || '(none)');
  });
  // A-51: filtering must preserve the native FontFaceSet methods, not only
  // hide aliases. Plain replacements were constructible and all iterators
  // were misleadingly named "iterator".
  t('fontset_own_methods', () => Object.getOwnPropertyNames(document.fonts).join(',') || '(none)');
  t('fontset_forEach_shape', () => nativeFunctionShape(document.fonts.forEach));
  t('fontset_entries_shape', () => nativeFunctionShape(document.fonts.entries));
  t('fontset_values_shape', () => nativeFunctionShape(document.fonts.values));
  t('fontset_keys_shape', () => nativeFunctionShape(document.fonts.keys));
  t('fontset_size_getter_shape', () => nativeFunctionShape(
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(document.fonts), 'size').get
  ));
  t('fontset_iterator_shapes', () => ['entries', 'values', 'keys'].map((name) => {
    const iterator = document.fonts[name]();
    return name + ':' + Object.prototype.toString.call(iterator) +
      ' next=' + nativeFunctionShape(iterator.next) +
      ' stableNext=' + (iterator.next === iterator.next) +
      ' iterableSelf=' + (iterator[Symbol.iterator]() === iterator) +
      ' proto=' + Object.getPrototypeOf(iterator).constructor.name;
  }).join(' | '));
  t('fontset_symbol_iterator_identity', () => {
    const symbolMethod = Object.getPrototypeOf(document.fonts)[Symbol.iterator];
    return 'same=' + (symbolMethod === document.fonts.values) +
      ' shape=' + nativeFunctionShape(symbolMethod);
  });
  t('fontset_iterator_for_of', () => {
    let count = 0;
    for (const face of document.fonts) count++;
    return count;
  });
  t('fontset_iterator_receiver', () => {
    const iterator = document.fonts.values();
    try {
      iterator.next.call({});
      return 'NO ERROR';
    } catch (error) {
      return error.name + ': ' + error.message;
    }
  });
  t('fontset_iterator_consistency', () => {
    const values = Array.from(document.fonts.values());
    const keys = Array.from(document.fonts.keys());
    const entries = Array.from(document.fonts.entries());
    let callbacks = 0;
    document.fonts.forEach(() => callbacks++);
    return 'size=' + document.fonts.size + ' values=' + values.length +
      ' keys=' + keys.length + ' entries=' + entries.length + ' callbacks=' + callbacks +
      ' entryPairs=' + entries.every((entry, index) => entry[0] === entry[1] && entry[0] === values[index]) +
      ' faces=' + values.map((face) => face.family).join(',');
  });
  // A-156 (live, plain-Chrome control): CSS @media (prefers-color-scheme)
  // and (prefers-reduced-motion) are evaluated by the ENGINE and cannot be
  // hooked, while the shield's A-58 matchMedia hook forces the profile's
  // light/no-preference defaults.  On a dark/motion-reduced HOST the two
  // worlds used to disagree (JS light + CSS dark).  The CDP injector now
  // emulates the same media features natively, so both must report the
  // profile defaults.  A-157: `(prefers-reduced-motion: no-preference)` used
  // to be forced false, contradicting its CSS query.
  t('a156_media_js', () => [
    matchMedia('(prefers-color-scheme: dark)').matches,
    matchMedia('(prefers-color-scheme: light)').matches,
    matchMedia('(prefers-reduced-motion: reduce)').matches,
    matchMedia('(prefers-reduced-motion: no-preference)').matches,
    matchMedia('(prefers-reduced-motion)').matches,
  ].join(','));
  t('a156_media_css', () => {
    const st = document.createElement('style');
    st.textContent =
      '@media (prefers-color-scheme: dark){#a156-d{color:rgb(1,2,3)}}' +
      '@media (prefers-color-scheme: light){#a156-l{color:rgb(1,2,3)}}' +
      '@media (prefers-reduced-motion: reduce){#a156-r{color:rgb(1,2,3)}}' +
      '@media (prefers-reduced-motion: no-preference){#a156-n{color:rgb(1,2,3)}}';
    document.head.appendChild(st);
    const probe = (id) => {
      const e = document.createElement('div');
      e.id = id;
      document.body.appendChild(e);
      return getComputedStyle(e).color === 'rgb(1, 2, 3)';
    };
    return [probe('a156-d'), probe('a156-l'), probe('a156-r'), probe('a156-n')].join(',');
  });
  // A-158 (live, plain-Chrome control): the A-80 get-only Proxy over the
  // computed CSSStyleDeclaration broke the five Web IDL methods with
  // TypeError: Illegal invocation.  All five must work like native —
  // getPropertyValue returns the same colour as `.color`, item() reads the
  // index, setProperty/removeProperty throw NoModificationAllowedError on a
  // computed declaration (not Illegal invocation), and inline styles remain
  // mutable through the same prototype methods.
  t('a158_style_methods', () => {
    const el = document.createElement('div');
    el.style.cssText = 'color: ActiveText; background-color: Canvas';
    document.body.appendChild(el);
    const cs = getComputedStyle(el);
    const res = [];
    try { res.push('gpv=' + cs.getPropertyValue('color')); } catch (e) { res.push('gpv=ERR:' + e.name); }
    try { res.push('gpp=' + cs.getPropertyPriority('color')); } catch (e) { res.push('gpp=ERR:' + e.name); }
    try { res.push('item=' + typeof cs.item(0)); } catch (e) { res.push('item=ERR:' + e.name); }
    try { cs.setProperty('color', 'rgb(1, 2, 3)'); res.push('set=ok'); } catch (e) { res.push('set=' + e.name); }
    try { cs.removeProperty('color'); res.push('rem=ok'); } catch (e) { res.push('rem=' + e.name); }
    try { res.push('iter=' + [...cs].length); } catch (e) { res.push('iter=ERR:' + e.name); }
    try { el.style.setProperty('color', 'rgb(4, 5, 6)'); res.push('inline=' + el.style.getPropertyValue('color')); } catch (e) { res.push('inline=ERR:' + e.name); }
    return res.join('|');
  });
  t('a158_style_method_shapes', () => ['getPropertyValue', 'getPropertyPriority', 'item', 'setProperty', 'removeProperty'].map(
    (m) => m + ':' + nativeFunctionShape(CSSStyleDeclaration.prototype[m])
  ).join(' | '));
  return Promise.all([
    __workerProbe('self.postMessage(String(navigator.hardwareConcurrency));'),
    __workerProbe('self.postMessage(String(navigator.deviceMemory));'),
    __workerProbe('self.postMessage(String(new Date().getTimezoneOffset()));'),
    // A-26: the spoofed objects must have the native shape — the right
    // prototype and NO own properties (the values live on the prototype).
    (typeof navigator.getBattery === 'function'
      ? navigator.getBattery().then((b) => 'proto=' + Object.getPrototypeOf(b).constructor.name +
          ' own=' + (Object.getOwnPropertyNames(b).join(',') || '(none)') +
          ' getter=' + nativeFunctionShape(Object.getOwnPropertyDescriptor(Object.getPrototypeOf(b), 'level').get))
      : Promise.resolve('no-battery-api')),
    (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices
      ? navigator.mediaDevices.enumerateDevices().then((d) => (!d.length ? 'no-devices' :
          'proto=' + Object.getPrototypeOf(d[0]).constructor.name +
          ' own=' + (Object.getOwnPropertyNames(d[0]).join(',') || '(none)')))
      : Promise.resolve('no-mediaDevices')),
    (navigator.gpu && navigator.gpu.requestAdapter
      ? navigator.gpu.requestAdapter().then((a) => (!a || !a.info ? 'no-adapter' :
          'proto=' + Object.getPrototypeOf(a.info).constructor.name +
          ' own=' + (Object.getOwnPropertyNames(a.info).join(',') || '(none)') +
          ' getter=' + nativeFunctionShape(Object.getOwnPropertyDescriptor(Object.getPrototypeOf(a.info), 'vendor').get) +
          ' infoGetter=' + nativeFunctionShape(Object.getOwnPropertyDescriptor(GPUAdapter.prototype, 'info').get)))
      : Promise.resolve('no-gpu')),
    navigator.userAgentData.getHighEntropyValues([]).then(
      (values) => 'keys=' + Object.keys(values).join(',') + ' json=' + JSON.stringify(values).slice(0, 200),
      (error) => 'ERR ' + error.name + ': ' + error.message
    ),
    navigator.userAgentData.getHighEntropyValues(['architecture']).then(
      (values) => 'keys=' + Object.keys(values).join(',') + ' arch=' + (values.architecture || '-'),
      (error) => 'ERR ' + error.name + ': ' + error.message
    ),
    navigator.userAgentData.getHighEntropyValues.call({}, ['platformVersion']).then(
      () => 'NO ERROR',
      (error) => error.name + ': ' + error.message
    ),
    // A-150: plain Chrome's WorkerNavigator does NOT expose webdriver (the
    // automation mixin is Window-only) or vendor/maxTouchPoints (Window-only
    // NavigatorID members).  The shield must not fabricate them in a worker.
    __workerProbe('self.postMessage(JSON.stringify((function(){var wp=WorkerNavigator.prototype;var out={inX:{},shape:{}};var ns=["webdriver","vendor","maxTouchPoints","platform","hardwareConcurrency","deviceMemory"];for(var i=0;i<ns.length;i++){var k=ns[i];out.inX[k]=k in navigator;var d=Object.getOwnPropertyDescriptor(wp,k);if(!d){out.shape[k]="none";continue;}var g=d.get||d.value;var c=null;try{new g();c=true;}catch(e){c=false;}out.shape[k]=JSON.stringify({kind:d.get?"get":"value",keys:Object.getOwnPropertyNames(g),ctor:c});}return out;})()));'),
    // A-151: SharedWorker scope — served from the page origin so it is a real
    // shared worker, not a blob.  The shield must inject there like in any
    // other worker (docs claim Worker/ServiceWorker coverage).
    (async () => {
      try {
        const sw = new SharedWorker('/shared-worker.js');
        return await new Promise((resolve) => {
          const tm = setTimeout(() => resolve(JSON.stringify({err: 'timeout'})), 5000);
          sw.port.onmessage = (e) => { clearTimeout(tm); resolve(JSON.stringify(e.data)); };
          sw.port.onerror = () => { clearTimeout(tm); resolve(JSON.stringify({err: 'port-error'})); };
          sw.port.start();
        });
      } catch (e) { return JSON.stringify({err: e.name + ':' + e.message}); }
    })(),
    // A-151: ServiceWorker scope.  Requires a secure context (127.0.0.1).
    (async () => {
      try {
        if (!('serviceWorker' in navigator)) return JSON.stringify({err: 'no-api'});
        const reg = await navigator.serviceWorker.register('/service-worker.js');
        const active = reg.active || await navigator.serviceWorker.ready.then((r) => r.active);
        return await new Promise((resolve) => {
          const tm = setTimeout(() => resolve(JSON.stringify({err: 'timeout'})), 8000);
          const ch = new MessageChannel();
          ch.port1.onmessage = (e) => { clearTimeout(tm); resolve(JSON.stringify(e.data)); };
          active.postMessage('go', [ch.port2]);
        });
      } catch (e) { return JSON.stringify({err: e.name + ':' + e.message}); }
    })()
  ]).then(async (vals) => {
    out.worker_cores = 'OK ' + vals[0];
    out.worker_dm = 'OK ' + vals[1];
    out.worker_tz = 'OK ' + vals[2];
    out.battery_shape = 'OK ' + vals[3];
    out.mediadev_shape = 'OK ' + vals[4];
    out.gpuinfo_shape = 'OK ' + vals[5];
    out.ch_empty_hints = 'OK ' + vals[6];
    out.ch_arch_hint = 'OK ' + vals[7];
    out.ch_bad_receiver = 'OK ' + vals[8];
    out.worker_nav_members = 'OK ' + vals[9];
    out.shared_worker = 'OK ' + vals[10];
    out.service_worker = 'OK ' + vals[11];
    // A-34: the voices arrive through the event (the native pattern)
    const voices = await __voiceData;
    if (voices && voices.length) {
      out.voices = 'OK ' + voices.length;
      out.voice0 = 'OK ' + voices[0].name;
      out.voices_event_fired = 'OK true';
      out.voice_shape = 'OK proto=' + Object.getPrototypeOf(voices[0]).constructor.name +
        ' own=' + (Object.getOwnPropertyNames(voices[0]).join(',') || '(none)') +
        ' getter=' + nativeFunctionShape(Object.getOwnPropertyDescriptor(Object.getPrototypeOf(voices[0]), 'name').get);
    } else {
      out.voices = 'OK 0';
      out.voice0 = 'OK none';
      out.voices_event_fired = 'OK false';
      out.voice_shape = 'OK no-voices-yet';
    }
    return out;
  });
}"""


@pytest.mark.live
def test_generated_shield_applies_and_never_throws(tmp_path):
    from rebrowser_playwright.async_api import async_playwright

    if not find_chrome_executable():
        pytest.skip("Chrome/Chromium executable not found on host")

    fp = generate_random_fingerprint("windows")
    # Guarantee at least one local-font alias on every host so the A-51
    # FontFaceSet filtering hooks are exercised rather than silently skipped.
    fp.fonts = [*list(fp.fonts), "Nazak Audit Missing Font 51"]
    profile = BrowserProfile(
        id="live_shield_audit",
        name="Live Shield Audit",
        fingerprint=fp,
        google=GoogleSettings(),
    )
    launcher = BrowserLauncher(profiles_dir=tmp_path / "profiles", extensions_dir=tmp_path / "exts")
    launched, pid, err = launcher.launch(profile, cdp_port=9455)
    assert launched is True, f"failed to launch Chrome: {err}"

    try:
        deadline = time.time() + 20
        applied = False
        while time.time() < deadline:
            st = launcher.get_stealth_status(profile.id)
            if st and st.get("applied"):
                applied = True
                break
            time.sleep(0.5)
        assert applied is True, "the CDP stealth injector never reported applied=True"

        cdp_info = launcher.get_cdp_info(profile.id)
        assert cdp_info is not None

        # UA-CH high-entropy values require a secure context.  data: URLs have
        # no userAgentData in plain Chrome, so they cannot validate this hook.
        class AuditPage(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/shared-worker.js":
                    body = SHARED_WORKER_JS.encode()
                    content_type = "text/javascript"
                elif self.path == "/service-worker.js":
                    body = SERVICE_WORKER_JS.encode()
                    content_type = "text/javascript"
                else:
                    body = b"<html><body>audit</body></html>"
                    content_type = "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if self.path.endswith("-worker.js"):
                    self.send_header("Service-Worker-Allowed", "/")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), AuditPage)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        audit_url = f"http://127.0.0.1:{server.server_port}/"

        # A-152: a second origin (a different port on the same loopback IP is
        # a different origin, so Chrome gives the frame its own OOPIF target).
        class FramePage(BaseHTTPRequestHandler):
            def do_GET(self):
                body = OOPIF_FRAME_PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        frame_server = ThreadingHTTPServer(("127.0.0.1", 0), FramePage)
        frame_thread = threading.Thread(target=frame_server.serve_forever, daemon=True)
        frame_thread.start()
        frame_port = frame_server.server_port

        async def probe():
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(cdp_info["http_endpoint"])
                ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto(audit_url)
                await page.wait_for_timeout(1200)
                res = await page.evaluate(PROBE)
                # A-152: dynamically inserted cross-origin iframe; read its
                # parse-time captured values from the frame context.
                await page.evaluate(
                    """(port) => {
                        const f = document.createElement('iframe');
                        f.src = 'http://127.0.0.1:' + port + '/frame';
                        document.body.appendChild(f);
                    }""",
                    frame_port,
                )
                frames = []
                deadline2 = time.time() + 8
                while time.time() < deadline2:
                    frames = [f for f in page.frames if f != page.main_frame and "/frame" in f.url]
                    if frames:
                        break
                    await page.wait_for_timeout(200)
                frame_res = None
                if frames:
                    try:
                        frame_res = await frames[0].evaluate(OOPIF_FRAME_PROBE)
                    except Exception as exc:  # pragma: no cover - diagnostic
                        frame_res = {"err": str(exc)}
                res["_oopif_frame"] = frame_res
                await browser.close()
                return res

        try:
            res = asyncio.run(probe())
        finally:
            for srv, thr in ((server, server_thread), (frame_server, frame_thread)):
                srv.shutdown()
                srv.server_close()
                thr.join(timeout=2)
        broken = {k: v for k, v in res.items() if isinstance(v, str) and v.startswith("THROWS")}
        assert not broken, f"shielded APIs throw at runtime (a broken hook is worse than no hook): {broken}"

        # A-152: a cross-origin iframe (OOPIF) must be shielded too, and at
        # PARSE time: the frame's inline head script captured these values
        # before any later read.  Both captured and live must be the profile's.
        from nazak.core.browser_launcher import get_chrome_version as _get_chrome_version
        from nazak.core.cdp_injector import build_runtime_user_agent as _build_runtime_user_agent
        from nazak.core.extension_generator import _quantized_device_memory as _quantized_dm

        expected_ua_oopif = _build_runtime_user_agent(
            fp.user_agent, _get_chrome_version(find_chrome_executable()) or ""
        )
        oopif = res.get("_oopif_frame")
        assert isinstance(oopif, dict) and "err" not in oopif, (
            f"the cross-origin iframe was not reachable or threw (A-152): {oopif}"
        )
        for phase in ("captured", "live"):
            frame_state = oopif.get(phase)
            assert isinstance(frame_state, dict), (
                f"the cross-origin iframe did not expose its {phase} values (A-152): {oopif}"
            )
            assert frame_state["hc"] == str(fp.hardware_concurrency), (
                f"the cross-origin iframe ({phase}) leaks the host hardwareConcurrency (A-152): {frame_state}"
            )
            assert frame_state["dm"] == str(_quantized_dm(fp.device_memory)), (
                f"the cross-origin iframe ({phase}) leaks the host deviceMemory (A-152): {frame_state}"
            )
            assert frame_state["lang"] == fp.languages[0], (
                f"the cross-origin iframe ({phase}) leaks the host language (A-152): {frame_state}"
            )
            assert frame_state["tz"] == str(fp.timezone_offset), (
                f"the cross-origin iframe ({phase}) leaks the host timezone (A-152): {frame_state}"
            )
            assert frame_state["ua"] == expected_ua_oopif, (
                f"the cross-origin iframe ({phase}) reports a host UA (A-152): {frame_state['ua']}"
            )
            assert frame_state["webdriver"] == "false", frame_state
            assert frame_state["vendor"] == "Google Inc.", frame_state
            assert frame_state["maxTouchPoints"] == str(fp.max_touch_points), frame_state
            assert frame_state["uaPlatform"] == "Windows", frame_state

        # the shield must report the PROFILE's values, not the host's
        assert res["cores"].endswith(str(fp.hardware_concurrency)), res["cores"]
        assert res["screen"].endswith(f"{fp.screen_width}x{fp.screen_height}"), res["screen"]
        # A-11/A-12: the window geometry must fit inside the spoofed screen and
        # the device pixel ratio must be the profile's (the host's own
        # properties are own instance accessors — a prototype-level override
        # is shadowed and never applies).
        assert "bad=none" in res["geometry"], f"incoherent window geometry: {res['geometry']}"
        dpr_reported = res["geometry"].split("dpr=")[1].split(" ")[0]
        assert float(dpr_reported) == float(fp.device_pixel_ratio), res["geometry"]
        assert res["tz_offset"].endswith(str(fp.timezone_offset)), res["tz_offset"]
        assert res["intl_dtf_tz"].endswith(fp.timezone), res["intl_dtf_tz"]
        assert res["languages"].endswith(",".join(fp.languages)), res["languages"]
        assert res["webgl_vendor"].endswith(fp.webgl_vendor), res["webgl_vendor"]
        assert res["webgl_renderer"].endswith(fp.webgl_renderer), res["webgl_renderer"]
        assert res["webdriver"].endswith("false"), res["webdriver"]
        assert res["plugins"].endswith("5"), res["plugins"]
        assert res["mimeTypes"].endswith("2"), res["mimeTypes"]

        # A-34: the FIRST read must return [] (the native pattern — the
        # voices load asynchronously and the page listens for the event).
        assert res["voices_first"].endswith("0"), (
            f"the first getVoices() must be empty like a real browser (A-34): {res['voices_first']}"
        )
        # A-03: the voice pool must arrive through the event and be the
        # PROFILE's (8..12 on Windows), not the host's (21 on the audit machine).
        voices = int(res["voices"].split()[-1])
        assert 8 <= voices <= 12, f"the host's voice pool leaked through: {voices} voices"
        assert res["voices_event_fired"].endswith("true"), (
            f"the voiceschanged event must fire like a real browser (A-34): {res['voices_event_fired']}"
        )
        assert "Microsoft" in res["voice0"] or "Google" in res["voice0"], res["voice0"]
        # A-28: the voice objects must carry NO own properties (the native
        # SpeechSynthesisVoice keeps its values on the prototype).
        if res["voice_shape"] not in ("OK no-voices-yet", "OK deferred"):
            assert "proto=SpeechSynthesisVoice" in res["voice_shape"], res["voice_shape"]
            assert "own=(none)" in res["voice_shape"], res["voice_shape"]
            assert "constructible=true" not in res["voice_shape"], (
                f"the voice objects carry own properties (A-28): {res['voice_shape']}"
            )

        # A-04: the same content must hash the SAME on every read (an unstable
        # canvas hash is a one-line automation tell).
        assert res["canvas_hash_1"] == res["canvas_hash_2"], (
            "the canvas hash is not stable for identical content (A-04)"
        )

        # A-05: the audio path must not recurse (it used to raise
        # "RangeError: Maximum call stack size exceeded").
        assert res["audio_render"].startswith("OK"), res["audio_render"]
        assert res["audio_channelData"].startswith("OK"), res["audio_channelData"]

        # A-07: the same string must measure the SAME width on every read (a
        # real browser returns one value; a per-call jitter is a tell).
        assert res["measure_1"] == res["measure_2"] == res["measure_3"], (
            f"the font metric is not stable for identical text (A-07): "
            f"{res['measure_1']} / {res['measure_2']} / {res['measure_3']}"
        )

        # A-22: the main canvas and the OffscreenCanvas must agree
        assert res["canvas_offscreen_match"].endswith("diff=0"), (
            f"the main and offscreen canvases render different images for the same "
            f"content (A-22): {res['canvas_offscreen_match']}"
        )

        # A-13: the WORKER scope must be shielded too — a page reads the real
        # navigator values there with a three-line probe.
        assert res["worker_cores"].endswith(str(fp.hardware_concurrency)), (
            f"the worker scope leaks the host's hardwareConcurrency (A-13): {res['worker_cores']}"
        )
        # navigator.deviceMemory only ever exposes 0.25/0.5/1/2/4/8 (the API
        # quantises it), so the shield reports the quantised profile value.
        from nazak.core.extension_generator import _quantized_device_memory

        expected_dm = _quantized_device_memory(fp.device_memory)
        assert res["worker_dm"].endswith(str(expected_dm)), (
            f"the worker scope leaks the host's deviceMemory (A-13): {res['worker_dm']} (expected {expected_dm})"
        )
        assert res["worker_tz"].endswith(str(fp.timezone_offset)), (
            f"the worker scope leaks the host's timezone offset (A-13): {res['worker_tz']}"
        )

        # A-150: the worker realm must NOT fabricate navigator members plain
        # Chrome does not expose there.  WorkerNavigator has no webdriver
        # (NavigatorAutomationInformation is Window-only) and no vendor /
        # maxTouchPoints (Window-only NavigatorID members); the old shield
        # installed all three as constructible makeNative getters.
        import json as _json

        worker_nav = _json.loads(res["worker_nav_members"][3:])
        assert worker_nav["inX"] == {
            "webdriver": False,
            "vendor": False,
            "maxTouchPoints": False,
            "platform": True,
            "hardwareConcurrency": True,
            "deviceMemory": True,
        }, f"worker navigator member presence diverged from plain Chrome (A-150): {worker_nav['inX']}"
        assert worker_nav["shape"]["webdriver"] == "none", worker_nav["shape"]
        assert worker_nav["shape"]["vendor"] == "none", worker_nav["shape"]
        assert worker_nav["shape"]["maxTouchPoints"] == "none", worker_nav["shape"]
        for member in ("platform", "hardwareConcurrency", "deviceMemory"):
            shape = _json.loads(worker_nav["shape"][member])
            assert shape["kind"] == "get" and "prototype" not in shape["keys"], (
                f"worker {member} getter is not native-shaped (A-150): {shape}"
            )
            assert shape["ctor"] is False, f"worker {member} getter is constructible (A-150): {shape}"

        # A-151: the shield must also reach SharedWorker and ServiceWorker
        # scopes (docs claim Worker/ServiceWorker coverage; previously only a
        # dedicated Worker was pinned).  Both must report the profile values
        # and keep WorkerNavigator's real member set (no Window-only members).
        from nazak.core.browser_launcher import get_chrome_version
        from nazak.core.cdp_injector import build_runtime_user_agent
        from nazak.core.extension_generator import _quantized_device_memory

        expected_ua = build_runtime_user_agent(fp.user_agent, get_chrome_version(find_chrome_executable()) or "")
        for scope_key in ("shared_worker", "service_worker"):
            raw = res[scope_key]
            assert raw.startswith("OK "), f"{scope_key} probe did not run: {raw}"
            scope = json.loads(raw[3:])
            assert "err" not in scope, f"{scope_key} probe failed: {scope}"
            assert scope["hc"] == str(fp.hardware_concurrency), (
                f"the {scope_key} scope leaks the host's hardwareConcurrency (A-151): {scope['hc']}"
            )
            assert scope["dm"] == str(_quantized_device_memory(fp.device_memory)), (
                f"the {scope_key} scope leaks the host's deviceMemory (A-151): {scope['dm']}"
            )
            assert scope["lang"] == fp.languages[0], (
                f"the {scope_key} scope leaks the host's language (A-151): {scope['lang']}"
            )
            assert scope["tz"] == str(fp.timezone_offset), (
                f"the {scope_key} scope leaks the host's timezone (A-151): {scope['tz']}"
            )
            assert scope["ua"] == expected_ua, (
                f"the {scope_key} scope reports a host UA instead of the profile UA (A-151): "
                f"{scope['ua']} (expected {expected_ua})"
            )
            for window_only in ("webdriver", "vendor", "maxTouchPoints"):
                assert scope["inX"][window_only] is False, (
                    f"the {scope_key} scope fabricates Window-only navigator.{window_only} (A-150/A-151)"
                )
            assert scope["vals"]["webdriver"] == "undefined", scope["vals"]
            assert scope["vals"]["vendor"] == "undefined", scope["vals"]
            assert scope["inX"]["platform"] is True, scope
            for window_only in ("webdriver", "vendor", "maxTouchPoints"):
                assert window_only not in scope["navOwn"], (
                    f"the {scope_key} prototype owns Window-only {window_only} (A-150/A-151): {scope['navOwn']}"
                )

        # A-151 (parse-time): the ServiceWorker's TOP-LEVEL script captured the
        # navigator surface before any message handler ran.  If the shield
        # landed late, these would be the host's values.
        sw_scope = json.loads(res["service_worker"][3:])
        parse_captured = sw_scope.get("parseCaptured")
        assert isinstance(parse_captured, dict), f"the ServiceWorker did not capture at parse time (A-151): {sw_scope}"
        assert parse_captured["hc"] == str(fp.hardware_concurrency), (
            f"the ServiceWorker's parse-time hardwareConcurrency is the host's (A-151): {parse_captured}"
        )
        assert parse_captured["dm"] == str(_quantized_device_memory(fp.device_memory)), (
            f"the ServiceWorker's parse-time deviceMemory is the host's (A-151): {parse_captured}"
        )
        assert parse_captured["lang"] == fp.languages[0], (
            f"the ServiceWorker's parse-time language is the host's (A-151): {parse_captured}"
        )
        assert parse_captured["tz"] == str(fp.timezone_offset), (
            f"the ServiceWorker's parse-time timezone is the host's (A-151): {parse_captured}"
        )
        assert parse_captured["ua"] == expected_ua, (
            f"the ServiceWorker's parse-time UA is the host's (A-151): {parse_captured['ua']}"
        )
        assert parse_captured["webdriver"] == "undefined", parse_captured
        assert parse_captured["vendor"] == "undefined", parse_captured
        assert parse_captured["maxTouchPoints"] == "undefined", parse_captured

        # A-44: the trap's deeper capture must be invisible to the page, and
        # custom stack formatting must keep its native CallSite[] type.
        assert res["stack_limit_initial"].endswith("10"), res["stack_limit_initial"]
        assert res["stack_limit_getter_delta"].endswith("0"), res["stack_limit_getter_delta"]
        assert res["stack_limit_error_delta"].endswith("0"), res["stack_limit_error_delta"]
        assert res["custom_stack_shape"].endswith("array=true traps=0"), res["custom_stack_shape"]

        # A-14/A-15: the shield must not leave own properties on the globals —
        # a real Chrome's navigator / mediaDevices / speechSynthesis instances
        # carry none, and the window carries no "__" properties of ours.
        assert res["nav_own_props"].endswith("(none)"), (
            f"the shield added own properties to the navigator instance (A-14): {res['nav_own_props']}"
        )
        assert res["md_own_props"].endswith("(none)") or res["md_own_props"].endswith("no-mediaDevices"), (
            f"the shield added own properties to navigator.mediaDevices (A-14): {res['md_own_props']}"
        )
        assert res["speech_own_props"].endswith("(none)") or res["speech_own_props"].endswith("no-speechSynthesis"), (
            f"the shield added own properties to window.speechSynthesis (A-14): {res['speech_own_props']}"
        )

        # A-26: the spoofed objects must have the native shape — the right
        # prototype class and NO own properties.
        if res["battery_shape"] != "OK no-battery-api":
            assert res["battery_shape"].startswith("OK proto=BatteryManager"), res["battery_shape"]
            assert "own=(none)" in res["battery_shape"], res["battery_shape"]
        if res["mediadev_shape"] != "OK no-mediaDevices":
            assert res["mediadev_shape"].startswith("OK proto=InputDeviceInfo"), res["mediadev_shape"]
            assert res["mediadev_shape"].endswith("own=(none)"), res["mediadev_shape"]
        if res["gpuinfo_shape"] != "OK no-gpu":
            assert res["gpuinfo_shape"].startswith("OK proto=GPUAdapterInfo"), res["gpuinfo_shape"]
            assert "own=(none)" in res["gpuinfo_shape"], res["gpuinfo_shape"]

        # A-27: the font aliases must not be visible in the FontFaceSet
        assert "size=0" in res["fontset"], f"the font aliases are visible (A-27): {res['fontset']}"
        assert "faces=(none)" in res["fontset"], f"the font aliases are visible (A-27): {res['fontset']}"
        assert res["win_dunder_own"].endswith("(none)"), (
            f"the shield left its own properties on the window (A-15): {res['win_dunder_own']}"
        )
        assert res["win_dunder_keys"].endswith("(none)"), (
            f"the shield left enumerable own properties on the window (A-15): {res['win_dunder_keys']}"
        )

        # A-17: the WebGL aliased ranges must come back as Float32Array pairs
        # (the host's shape) — a scalar there exposes the patch.
        assert "point=Float32Array" in res["webgl_aliased"], res["webgl_aliased"]
        assert "line=Float32Array" in res["webgl_aliased"], res["webgl_aliased"]

        # A-156/A-157: the CSS @media world and the JS matchMedia hook must
        # agree on the profile's defaults (light scheme, no reduced-motion
        # preference).  A dark/motion-reduced host used to leak through CSS
        # alone; `no-preference` used to be forced false in JS.
        assert res["a156_media_js"].endswith("false,true,false,true,false"), (
            f"JS matchMedia disagrees with the profile's media defaults (A-156/A-157): {res['a156_media_js']}"
        )
        assert res["a156_media_css"].endswith("false,true,false,true"), (
            f"CSS @media disagrees with the profile's media defaults (A-156): {res['a156_media_css']}"
        )

        # A-158: the CSSStyleDeclaration methods must work through the A-80
        # get-only Proxy (they used to throw TypeError: Illegal invocation).
        #  * getPropertyValue returns the same mapped colour as `.color`;
        #  * item() reads the index; iteration works;
        #  * setProperty/removeProperty throw NoModificationAllowedError on a
        #    computed declaration (native), not Illegal invocation;
        #  * inline styles stay mutable through the same (patched) methods.
        a158 = res["a158_style_methods"]
        assert a158.startswith("OK "), f"A-158 probe did not run: {a158}"
        parts = a158[3:].split("|")
        assert parts[0].startswith("gpv=rgb("), f"getPropertyValue failed (A-158): {a158}"
        assert parts[1] == "gpp=", f"getPropertyPriority failed (A-158): {a158}"
        assert parts[2].startswith("item=") and "ERR" not in parts[2], f"item() failed (A-158): {a158}"
        assert parts[3] == "set=NoModificationAllowedError", (
            f"computed setProperty must throw NoModificationAllowedError (A-158): {a158}"
        )
        assert parts[4] == "rem=NoModificationAllowedError", (
            f"computed removeProperty must throw NoModificationAllowedError (A-158): {a158}"
        )
        iter_count = int(parts[5].split("=", 1)[1])
        assert iter_count > 400, f"computed style iteration broke (A-158): {a158}"
        assert parts[6] == "inline=rgb(4, 5, 6)", f"inline style mutation broke (A-158): {a158}"
        shapes = res["a158_style_method_shapes"]
        for method, length in (
            ("getPropertyValue", "length=1"),
            ("getPropertyPriority", "length=1"),
            ("item", "length=1"),
            ("setProperty", "length=2"),
            ("removeProperty", "length=1"),
        ):
            idx = shapes.find(method + ":")
            assert idx != -1, f"method shape missing for {method} (A-158): {shapes}"
            seg = shapes[idx:].split(" | ")[0]
            assert (
                "keys=length,name" in seg and length in seg and "native=true" in seg and "constructible=false" in seg
            ), f"{method} is not native-shaped after A-158: {seg}"

        # A-18: the Client Hints platform is the OS name, and the uaData object
        # carries the real UAData prototype members.
        expected_ch = "Windows" if "Win" in fp.platform else ("macOS" if "Mac" in fp.platform else "Linux")
        assert res["ch_platform"].endswith(expected_ch), (
            f"the Client Hints platform must be the OS name (A-18): {res['ch_platform']}"
        )
        assert "getHighEntropyValues" in res["ch_proto"], (
            f"the userAgentData object must be a real UAData instance (A-18): {res['ch_proto']}"
        )

        # A-48 + A-149: a host with the native inline-PDF collections is passed
        # through untouched; a host without them gets the synthetic intermediate
        # layer. Either way the collection shape and identity must match plain
        # Chrome.
        assert res["plugins_native_passthrough"].endswith("true") or res["plugins_intermediate_layer"].endswith(
            "true"
        ), f"neither the native collection nor the synthetic fallback is installed: {res['plugins_native_passthrough']}"
        assert res["plugin_identity_consistency"].endswith("true"), res["plugin_identity_consistency"]
        assert res["mimetype0_shape"].endswith("own=(none)"), res["mimetype0_shape"]
        for key in ("plugins_shape", "plugin0_shape", "mimetypes_shape"):
            assert "keys=length,name,prototype" not in res[key], res[key]
            assert "constructible=true" not in res[key], res[key]

        def _probe_value(key: str) -> str:
            value = res[key]
            return value[3:] if value.startswith("OK ") else value

        if res["plugins_native_passthrough"].endswith("true"):
            # A-149 (plain-Chrome control): the real legacy platform objects'
            # exotic delete/defineProperty semantics and the propertyIsEnumerable
            # quirk.  The synthetic fallback cannot reproduce Blink's exotic
            # internal methods, so these are pinned only for the native path.
            del_parts = _probe_value("a149_delete_define").split(" / ")
            assert del_parts == [
                "false:in=true",
                "TypeError|Failed to set an indexed property [0] on 'PluginArray': Index property setter is not supported.",
                "true",
                "false:in=true",
                "TypeError",
                "false",
                "true",
                "true",
            ], f"exotic delete/defineProperty semantics diverged from plain Chrome: {res['a149_delete_define']}"
            pie = _probe_value("a149_pie_keys").split(" / ")
            assert pie[:3] == ["false", "false", "false"], f"propertyIsEnumerable quirk lost: {res['a149_pie_keys']}"
            assert pie[3:6] == ["0,1,2,3,4", "0,1", "0,1"], res["a149_pie_keys"]
            assert pie[6] == "10", res["a149_pie_keys"]
            assert pie[7] == "0,1,application/pdf,text/pdf", res["a149_pie_keys"]
            assert _probe_value("a149_plugin_mime_identity") == " / ".join(
                [
                    "true",
                    "true",
                    "true",
                    "true",
                    "true",
                    "true",
                    "application/pdf",
                    "application/pdf",
                    "application/pdf",
                ]
            ), res["a149_plugin_mime_identity"]

        for shape_key in ("battery_shape", "voice_shape", "gpuinfo_shape"):
            if "no-" not in res[shape_key]:
                assert "constructible=true" not in res[shape_key], res[shape_key]
                assert "keys=length,name,prototype" not in res[shape_key], res[shape_key]

        # A-49: Intl constructors are constructible (unlike Web API methods),
        # but their static supportedLocalesOf methods and audio getters are
        # not.  Bound/plain stand-ins must not expose an extra prototype.
        for shape_key, expected_name, expected_length, constructible in (
            ("intl_nf_constructor_shape", "NumberFormat", 0, "true"),
            ("intl_dtf_constructor_shape", "DateTimeFormat", 0, "true"),
        ):
            assert res[shape_key].startswith("OK keys=length,name,prototype,supportedLocalesOf "), res[shape_key]
            assert (
                f"name={expected_name} length={expected_length} constructible={constructible} native=true"
                in res[shape_key]
            ), f"non-native Intl constructor shape (A-49): {res[shape_key]}"
        for shape_key, expected_name, expected_length in (
            ("intl_nf_static_shape", "supportedLocalesOf", 1),
            ("intl_dtf_static_shape", "supportedLocalesOf", 1),
            ("audio_sample_getter_shape", "get sampleRate", 0),
            ("audio_channels_getter_shape", "get numberOfChannels", 0),
        ):
            assert res[shape_key].startswith("OK keys=length,name "), res[shape_key]
            assert f"name={expected_name} length={expected_length} constructible=false native=true" in res[shape_key], (
                f"non-native Intl/audio function shape (A-49): {res[shape_key]}"
            )

        # A-137 (live-measured vs plain Chrome 158): getHighEntropyValues()
        # ALWAYS returns the low-entropy members brands/mobile/platform plus
        # the requested hints, with keys in the native FIXED alphabetical
        # order — plain Chrome answered `brands,mobile,platform` for [] and
        # `architecture,brands,mobile,platform` for ['architecture'].
        assert res["ch_empty_hints"].startswith("OK keys=brands,mobile,platform "), res["ch_empty_hints"]
        assert res["ch_arch_hint"].startswith("OK keys=architecture,brands,mobile,platform "), res["ch_arch_hint"]
        assert res["ch_bad_receiver"].startswith("OK TypeError:"), res["ch_bad_receiver"]
        assert res["ch_tojson_bad_receiver"].startswith("OK TypeError:"), res["ch_tojson_bad_receiver"]
        assert res["performance_now_owner"].endswith("false/true"), res["performance_now_owner"]
        assert res["performance_now_monotonic"].endswith("true"), res["performance_now_monotonic"]
        assert res["intl_nf_own"].endswith("length,name,prototype,supportedLocalesOf"), res["intl_nf_own"]
        assert res["intl_nf_without_new"].startswith("OK"), res["intl_nf_without_new"]

        # A-53: the filtering method must return the browser's FontFaceSet
        # iterator, not an eagerly materialized Array Iterator.
        assert res["fontset_iterator_shapes"].count("[object FontFaceSet Iterator]") == 3, res[
            "fontset_iterator_shapes"
        ]
        assert "Array Iterator" not in res["fontset_iterator_shapes"], res["fontset_iterator_shapes"]
        assert res["fontset_iterator_shapes"].count("stableNext=true") == 3, res["fontset_iterator_shapes"]
        assert res["fontset_iterator_shapes"].count("iterableSelf=true") == 3, res["fontset_iterator_shapes"]
        assert res["fontset_iterator_receiver"].startswith("OK TypeError:"), res["fontset_iterator_receiver"]
        assert res["fontset_iterator_for_of"].endswith("0"), res["fontset_iterator_for_of"]
        assert res["fontset_symbol_iterator_identity"].startswith("OK same=true"), res[
            "fontset_symbol_iterator_identity"
        ]
        assert "constructible=false native=true" in res["fontset_symbol_iterator_identity"], res[
            "fontset_symbol_iterator_identity"
        ]

        # A-51: FontFaceSet filtering must not replace native methods with
        # constructible/generically-named JavaScript functions.
        for shape_key, expected_name in (
            ("fontset_forEach_shape", "forEach"),
            ("fontset_entries_shape", "entries"),
            ("fontset_values_shape", "values"),
            ("fontset_keys_shape", "keys"),
            ("fontset_size_getter_shape", "get size"),
        ):
            assert res[shape_key].startswith("OK keys=length,name "), res[shape_key]
            assert f"name={expected_name}" in res[shape_key], res[shape_key]
            assert "constructible=false native=true" in res[shape_key], res[shape_key]
        assert res["fontset_own_methods"].endswith("(none)"), res["fontset_own_methods"]
        assert "entryPairs=true" in res["fontset_iterator_consistency"], res["fontset_iterator_consistency"]
        assert "size=0 values=0 keys=0 entries=0 callbacks=0" in res["fontset_iterator_consistency"], res[
            "fontset_iterator_consistency"
        ]

        # A-54: UAData itself must not carry five synthetic own data/method
        # properties. Its native interface prototype remains in the chain.
        assert res["ch_own_props"].endswith("(none)"), res["ch_own_props"]
        assert res["ch_layer_descriptors"].endswith(
            "brands=getter,mobile=getter,platform=getter,getHighEntropyValues=function,toJSON=function"
        ), res["ch_layer_descriptors"]
        assert res["ch_native_proto_chain"].endswith("true"), res["ch_native_proto_chain"]

        # A-46: native methods have only length/name own properties and are
        # not constructible.  String(fn) alone is not enough evidence.
        for shape_key, expected_name, expected_length in (
            ("ch_high_entropy_shape", "getHighEntropyValues", 1),
            ("ch_tojson_shape", "toJSON", 0),
            ("performance_now_shape", "now", 0),
        ):
            assert res[shape_key].startswith("OK keys=length,name "), res[shape_key]
            assert f"name={expected_name} length={expected_length} constructible=false native=true" in res[shape_key], (
                f"non-native function shape (A-46): {res[shape_key]}"
            )

        # A-24: the UNMASKED_* parameters follow the native semantics — null
        # before the extension is requested, the profile's vendor after.
        assert res["webgl_unmasked_before"].endswith("webgl1=null webgl2=null"), (
            f"the UNMASKED_* parameters must be null before the extension is requested "
            f"(A-24): {res['webgl_unmasked_before']}"
        )
        assert fp.webgl_vendor in res["webgl_unmasked_after"], (
            f"the UNMASKED_VENDOR must be the profile's after the extension (A-24): {res['webgl_unmasked_after']}"
        )
        assert res["webgl_ext_shape"].endswith("getParameter=undefined"), (
            f"the extension object must keep its native shape (A-24): {res['webgl_ext_shape']}"
        )
    finally:
        launcher.stop(profile.id)
