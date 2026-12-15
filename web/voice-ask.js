'use strict';
// NovaVoiceAsk.asks(text): true when what you said or typed asks her to answer out loud ("talk to
// me", "say it out loud", "send a voice message"). With "Silent replies" ticked under the gear,
// that one reply is spoken all the same; the box stays ticked and the next reply is silent again
// (app.js voiceAsks). A request not to ("don't talk", "no voice") never counts.
// Loaded before app.js; also loadable by node, for tests/test_silent_replies.py.
(() => {
  const NO = /\b(don'?t|do not|dont|never|no need to|stop|quit|without|not)\b[^.?!]{0,24}\b(talk|talking|speak|speaking|say|voice|aloud|out loud)\b|\bno (voice|talking|speaking)\b|\b(quietly|silently|in silence)\b/i;
  const YES = [
    /\b(out loud|aloud|outloud)\b/i,                                         // "say it out loud", "read it aloud"
    /\bvoice (message|note|memo|reply|clip|answer)\b/i,                      // "send me a voice message"
    /\b(with|in|use|using) (your|a|the) voice\b|\bby voice\b|\bvoice it\b/i, // "answer with your voice"
    /\b(talk|speak)(ing)? (to|with) me\b/i,                                  // "talk to me"
    /\bspeak (up|it|that|this)\b/i,
    /^\W*(please\W+)?(talk|speak)\b/i,                                       // "talk", "speak, please"
    /\b(can|could|would|will) you (please |just )?(talk|speak|say it|say that)\b(?! about)/i,
    /\b(i want|i'd like|let me) (to )?hear (you|it|your voice)\b/i,
    /\btell me (out loud|aloud|by voice)\b/i,
  ];

  function asks(text) {
    const said = String(text || '');
    if (!said.trim() || NO.test(said)) return false;
    return YES.some((re) => re.test(said));
  }

  const api = { asks };
  if (typeof window !== 'undefined') window.NovaVoiceAsk = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
