' Day 23 (clearstream-nas/docs/STREAMING.md "Day 23: Roku plays through a NAS drop"; family promise 1): a Video error
' while the NAS doesn't answer keeps the session and the spot, probes quietly every 2 s and never gives up. The flow
' tests drive PlayerScreen's own handlers with PlayerTests.brs's stage.

' Stand-in for source/Screen.brs's csRequestWithin (not packed): recorded as csRequest's asks are.
sub csRequestWithin(id as string, path as string, timeoutMs as integer)
    m.asked.Push({ id: id, method: "GET", path: path, body: invalid, timeoutMs: timeoutMs })
end sub

sub d23Stage(code as integer, bufferEnd as dynamic)
    playerStage()
    m.started = true
    m.session = "s1"
    m.position = 600
    m.sessionStart = 590
    m.bufferEnd = bufferEnd
    m.drops = 0
    m.DROP_PROBE_MS = 4000
    m.probeClock = CreateObject("roTimespan")
    m.video = { errorMsg: "network", errorCode: code, position: 600, state: "error", control: "play" }
    m.spinner = { control: "stop", visible: true }
    m.errcheckTimer = { duration: 4, control: "stop" }
    m.dropTimer = { duration: 2, control: "stop" }
    m.loading = { visible: false, setFocus: sub(_f as boolean)
    end sub }
end sub

' The asks of one kind ("stop..." DELETEs, "session" starts, "errcheck" probes).
function d23Asks(prefix as string) as integer
    n = 0
    for each a in m.asked
        if Left(a.id, Len(prefix)) = prefix then n = n + 1
    end for
    return n
end function

sub day23FlowTests()
    ' 40 s held at the error, the NAS gone for 10 probes (~20 s).
    d23Stage(-1, 640)
    onVideoError()
    eq("d23: the error probes /stats, says nothing", [d23Asks("errcheck"), m.asked[0].path, m.loadingStatus.text], [1, "/api/media/hls/s1/stats", ""])
    onErrcheckTimeout()
    ' Was "Reconnecting...", the session's DELETE and a new start 2 s later.
    eq("d23: first miss with film held is silent, no DELETE, no new start", [m.loadingStatus.text, d23Asks("stop"), d23Asks("session"), m.retryTimer.control], ["", 0, 0, "stop"])
    eq("d23: the next probe within 2 s", [m.dropTimer.control, m.dropTimer.duration <= 2], ["start", true])
    for i = 1 to 9
        onDropProbe()
        onErrcheckTimeout()
    end for
    eq("d23: then the words, at the reached spot", m.loadingStatus.text, csDropWords(600))
    ' Was "The stream stopped and couldn't restart." after the 4th.
    eq("d23: ten misses: still trying, still the same session", [d23Asks("errcheck"), d23Asks("stop"), d23Asks("session"), m.session, m.dropTimer.control], [10, 0, 0, "s1", "start"])

    ' Its film had run out (1 s held): the words at the first miss.
    d23Stage(-1, 601)
    onVideoError()
    onErrcheckTimeout()
    eq("d23: buffer ended: the words at once", m.loadingStatus.text, csDropWords(600))
    ' No segment ever seen (an OS without downloadedSegment): unknown, so the words, which are true by then.
    d23Stage(-2, invalid)
    onVideoError()
    onErrcheckTimeout()
    eq("d23: buffer unknown: the words", m.loadingStatus.text, csDropWords(600))
end sub

sub day23StartTests()
    ' A new start the NAS doesn't answer mid-film (status 0): every 2 s, never the end.
    d23Stage(-1, invalid)
    down = { ok: false, status: 0, headers: [], error: csErrorText(0, "") }
    for i = 1 to 6
        startSession(600)
        onSession(down)
    end for
    ' Was fail(): "Can't reach the server. ... Press Back to return." after the 4th.
    ' Review S6: the drop's probe asks again (dropTimer), not a new start (retryTimer).
    eq("d23: start unanswered x6 mid-film: still trying at the spot", [m.loadingStatus.text, m.dropTimer.control, m.dropTimer.duration, m.retrySpot], [csDropWords(600), "start", 2, 600])
    ' Before it played, as before: 4 tries, then the words and Back.
    d23Stage(-1, invalid)
    m.started = false
    for i = 1 to 5
        startSession(0)
        onSession(down)
    end for
    eq("d23: the first start still ends after 4 tries", Instr(1, m.loadingStatus.text, "Press Back to return.") > 0, true)
end sub

sub day23Tests()
    ' downloadedSegment (Roku: Status 0 = arrived, SegStart s, SegDuration ms; SegType 1 audio, 2 video, 3 captions, 0 mux).
    eq("d23 segment end: video, ms as a string", csSegmentEnd({ Status: 0, SegType: 2, SegStart: 600, SegDuration: "6000" }, invalid), 606)
    eq("d23 segment end: muxed, ms as a number", csSegmentEnd({ Status: 0, SegType: 0, SegStart: 12.5, SegDuration: 4000 }, invalid), 16.5)
    eq("d23 segment end: a failed download moves nothing", csSegmentEnd({ Status: -1, SegType: 2, SegStart: 612, SegDuration: "6000" }, 606), 606)
    eq("d23 segment end: audio, captions, junk move nothing", [csSegmentEnd({ Status: 0, SegType: 1, SegStart: 900, SegDuration: 6000 }, 606), csSegmentEnd({ Status: 0, SegType: 3, SegStart: 900 }, 606), csSegmentEnd(invalid, 606), csSegmentEnd({ Status: 0 }, 606)], [606, 606, 606, 606])
    eq("d23 segment end: a seek back moves it back", csSegmentEnd({ Status: 0, SegType: 2, SegStart: 60, SegDuration: "6000" }, 606), 66)
    eq("d23 segment end: no length, its start", csSegmentEnd({ SegStart: 30 }, invalid), 30)
    eq("d23 ahead", [csBufferAhead(640, 600), csBufferAhead(invalid, 600)], [40, invalid])
    eq("d23 network codes", [csNetError(-1), csNetError(-2), csNetError(-3), csNetError(-5), csNetError(0), csNetError(invalid)], [true, true, false, false, false, false])
    eq("d23 reach", [csReach(true, 200), csReach(false, 0), csReach(false, 502), csReach(false, 503), csReach(false, 404), csReach(false, 403)], ["alive", "none", "none", "none", "gone", "gone"])

    ' The rule.
    eq("d23 act: unanswered, film held: wait, silent", csDropAct(true, "none", 40, 0, 0, 600), { act: "wait", words: "" })
    eq("d23 act: unanswered again: the words", csDropAct(true, "none", 40, 1, 0, 600), { act: "wait", words: csDropWords(600) })
    eq("d23 act: unanswered, 2 s or less held, or unknown: the words", [csDropAct(true, "none", 2, 0, 0, 600).words, csDropAct(true, "none", invalid, 0, 0, 600).words], [csDropWords(600), csDropWords(600)])
    eq("d23 act: unanswered after any error code: wait (never give up)", [csDropAct(false, "none", 40, 0, 4, 600).act, csDropAct(true, "none", 0, 50, 4, 600).act], ["wait", "wait"])
    eq("d23 act: back, session there, network error: the same session", csDropAct(true, "alive", 40, 3, 0, 600), { act: "same", words: "" })
    eq("d23 act: the same session failed once: a new one", csDropAct(true, "alive", 40, 0, 1, 600).act, "old")
    eq("d23 act: a media error, or the session gone: as before", [csDropAct(false, "alive", 40, 0, 0, 600).act, csDropAct(true, "gone", 40, 2, 0, 600).act], ["old", "old"])
    eq("d23 wait: probes start 2 s apart", [csDropWait(0.1), csDropWait(1.5), csDropWait(4)], [1.9, 0.5, 0.2])
    eq("d23 words", csDropWords(3725), "Can't reach your NAS right now. Going on from 1:02:05 when it answers...")
end sub

' Day 23 review (S6): a stalled NAS gets no new start until it answers a /healthz probe, and a drop of 10 minutes or
' more comes back paused.
sub day23ReviewTests()
    eq("d23r held: none, 9:59, 10:00", [csDropHeld(invalid, 1000), csDropHeld(1000, 1599), csDropHeld(1000, 1600)], [false, false, true])
    eq("d23r words held", csDropWords(3725, true), "Can't reach your NAS right now. Your film will be paused at 1:02:05 when it answers...")

    ' A start mid-film the NAS doesn't answer: probes, never another start, until /healthz answers.
    d23Stage(-1, invalid)
    m.errcheckTimer = { duration: 5, control: "stop" }
    down = { ok: false, status: 0, headers: [], error: csErrorText(0, "") }
    startSession(600)
    onSession(down)
    for i = 1 to 20
        onDropProbe()
        onErrcheckTimeout() ' the probe's backstop: no answer
    end for
    ' Was a new start every ~32 s (30 s limit + 2 s), each one a session a stalled NAS could make late.
    eq("d23r: 20 unanswered probes, 1 start, all /healthz", [d23Asks("session"), d23Asks("reach"), m.asked[m.asked.Count() - 1].path, m.asked[m.asked.Count() - 1].timeoutMs, m.dropTimer.control], [1, 20, "/healthz", 4000, "start"])
    onDropProbe()
    onNasProbe(false) ' answered, not OK (a 502 from what stands in front of it)
    eq("d23r: a failed answer: still no start", [d23Asks("session"), m.dropTimer.control, m.loadingStatus.text], [1, "start", csDropWords(600)])
    onDropProbe()
    onNasProbe(true)
    eq("d23r: it answers: one start at the spot", [d23Asks("session"), playerLastStart(), m.reaching], [2, "600", false])
    onNasProbe(true) ' a late duplicate changes nothing
    eq("d23r: one answer, one start", d23Asks("session"), 2)

    ' The overnight drop: the words say it will be paused, and the session comes back held.
    d23Stage(-1, 640)
    m.viewerPaused = false
    m.choseToPlay = false
    onVideoError()
    onErrcheckTimeout()
    eq("d23r: a drop starts its clock", m.dropSince <> invalid, true)
    m.dropSince = nowSec() - 601
    onDropProbe()
    onErrcheckTimeout()
    eq("d23r: after 10 minutes the words say paused", m.loadingStatus.text, csDropWords(600, true))
    m.clock = CreateObject("roTimespan")
    m.beatClock = CreateObject("roTimespan")
    m.metrics = {}
    m.waiting = 1 ' attach (a Video node) is the device's: the session is left pending
    onSession({ ok: true, status: 200, headers: [], data: { session: "s2", playlist: "/p.m3u8" } })
    eq("d23r: back after 10 min: held paused", [m.viewerPaused, csSessionStart(m.viewerPaused, m.choseToPlay), m.dropSince, m.pendingSession.session], [true, "hold", invalid, "s2"])

    ' A short drop plays on.
    d23Stage(-1, 640)
    m.viewerPaused = false
    onVideoError()
    onErrcheckTimeout()
    m.dropSince = nowSec() - 60
    m.clock = CreateObject("roTimespan")
    m.beatClock = CreateObject("roTimespan")
    m.metrics = {}
    m.waiting = 1
    onSession({ ok: true, status: 200, headers: [], data: { session: "s2", playlist: "/p.m3u8" } })
    eq("d23r: back after a minute: plays on", [m.viewerPaused, m.dropSince], [false, invalid])
end sub
