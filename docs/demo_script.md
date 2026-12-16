# Signoff demo video script (about 90 seconds)

Voiceover: `.cache/video/signoff_voiceover.wav` (generated with Gemini TTS, voice "Charon").
Record the screen at http://127.0.0.1:8000/ while following the cues, then lay the voiceover on top.

Before recording: open PR #1, PR #2 and the Memory tab once so everything is loaded.

## 1. Problem (0:00–0:13)
*Screen: PR #1, "612 lines changed".*

AI coding agents now write pull requests faster than any team can review them. One PR can change six hundred lines,
and the one risky choice hides in the noise.

## 2. Solution (0:13–0:24)
*Screen: the stat cards: 612 lines → 6 decisions.*

Signoff changes what you review: not the diff, the decisions. This PR holds just six real decisions, and only the new
ones need a human.

## 3. What we built (0:24–1:10)
*Screen: memory card (top right) → swipe card PR1-D4, point at the evidence, swipe left to block →
"Last remembered P-14" → click PR #2 ("All caught up") → Audit record tab → Memory graph, click PR1-D4.*

Signoff reads the agent's session from its Entire checkpoint, pulls out each decision, and checks each one live
against team memory in Cognee: incidents, standards and past sign-offs. Five are cleared by precedent. One is a
conflict: the agent removed the login rate limiter because tests were slow. Cognee recalls a credential-stuffing
incident and our authentication standard, and Snyk flags the same lines as high severity, so I block it. Every human
sign-off is saved to Cognee as precedent, and it survives restarts. The next PR repeats those patterns: four
decisions, all cleared. Nothing left for me. An audit record and a memory graph show exactly why.

## 4. How it scales (1:10–1:30)
*Screen: "All caught up" on PR #2, or the README banner.*

And it scales. Every sign-off becomes precedent, so each review needs less human time than the last, and Hotdata
tracks that trend. More agents, more pull requests, the same small set of decisions for people to own.
Signoff: review the decisions, not the diff.
