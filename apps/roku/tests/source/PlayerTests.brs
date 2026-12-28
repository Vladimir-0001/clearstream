' Day 12 review fixes (clearstream-nas/docs/PLAY-NOW.md "Day 12 review fixes: TV and Roku"): PlayerScreen's own
' session flow, run in brs-node. scripts/test.sh packs components/screens/PlayerScreen.brs beside this file; its
' functions read and write `m`, which here is the runner's global `m`, so its nodes are stood in by plain
' associative arrays and csRequest (source/Screen.brs, not packed) by the recorder below. Nothing calls init().

' Stand-in for source/Screen.brs's csRequest: records the asks instead of starting a task.
sub csRequest(id as string, method as string, path as string, body as dynamic)
    m.asked.Push({ id: id, method: method, path: path, body: body }) ' day 18: the body too (a save's point)
end sub

sub playerStage()
    m.asked = []
    m.MAX_RECOVERIES = 4
    m.MAX_LIMIT_WAITS = 10
    m.global = { hevc: false }
    m.mediaId = 7
    m.audio = 0
    m.audioWant = invalid
    m.info = invalid
    m.startAfterInfo = invalid
    m.startSeq = 0
    m.takenText = ""
    m.encoderStop = invalid
    m.recoveries = 0
    m.limitWaits = 0
    m.retrySpot = invalid
    m.closing = false
    m.position = 0
    m.loading = { visible: false }
    m.loadingStatus = { text: "" }
    m.retryTimer = { duration: 0, control: "stop" }
    m.takenTimer = { duration: 12, control: "stop" } ' day 14: the screens card's asking again (startSession stops it)
    m.dropTimer = { duration: 2, control: "stop" } ' day 23: a NAS-drop probe's wait (startSession stops it)
    m.nasFailed = false ' lost place: fail() stops its ask and hides its card (LostPlaceTests.brs)
    m.savedTimer = { duration: 0.5, control: "stop" }
    m.lostShown = false
    m.lostPlace = { visible: false }
end sub

' The start of the last /hls ask, in seconds ("" when none).
function playerLastStart() as string
    if m.asked.Count() = 0 then return ""
    path = m.asked[m.asked.Count() - 1].path
    i = Instr(1, path, "start=")
    if i = 0 then return ""
    rest = Mid(path, i + 6)
    j = Instr(1, rest, "&")
    if j > 0 then rest = Left(rest, j - 1)
    return rest
end function

sub playerTests()
    limited = { ok: false, status: 429, headers: [{ "retry-after": "3" }], error: "Try again in 3 seconds." }
    busy = { ok: false, status: 503, headers: [], error: "The server is busy with other films." }

    ' The 429's own wait asks again where that start asked (day 12), once.
    playerStage()
    startSession(600)
    onSession(limited)
    eq("player: a 429 waits Retry-After", [m.retryTimer.duration, m.retryTimer.control, m.loadingStatus.text], [3, "start", csSlowDownWords()])
    m.position = 640
    onRetry()
    eq("player: the 429's retry asks its own spot", playerLastStart(), "600")
    eq("player: once", m.retrySpot, invalid)

    ' A start of its own after the 429 (Skip ahead, a recovery) spends that spot: its 503's retry asks m.position.
    playerStage()
    startSession(600)
    onSession(limited)
    startSession(900) ' skipDamage, before the 429's wait ran out
    eq("player: a new start clears the 429's spot", m.retrySpot, invalid)
    onSession(busy)
    eq("player: the 503 restarts the timer", [m.retryTimer.duration, m.retryTimer.control], [2, "start"])
    m.position = 905
    onRetry()
    ' Was "600": the old 429 spot, so the film jumped back 5 minutes.
    eq("player: the 503's retry asks m.position, not the old 429 spot", playerLastStart(), "905")

    ' Day 13: a start of its own stops a pending retry. Before, the 429's timer kept running past startSession(900)
    ' and its late fire (onRetry) started a second session for the same viewing.
    playerStage()
    startSession(600)
    onSession(limited)
    startSession(900) ' Skip ahead, before the 429's wait ran out
    eq("player: a new start stops the 429's pending retry", m.retryTimer.control, "stop")
    eq("player: one ask for that start", m.asked.Count(), 2)

    ' The same for a recovery's back-off (recoverFromError's timer) overtaken by a start of its own.
    playerStage()
    startSession(300)
    onSession(busy)
    eq("player: the 503 waits", m.retryTimer.control, "start")
    startSession(420)
    eq("player: a new start stops the 503's pending retry", m.retryTimer.control, "stop")

    ' A start waiting for playback-info's tracks also spends it: the info's own start follows.
    playerStage()
    startSession(600)
    onSession(limited)
    m.audioWant = 2
    startSession(700)
    eq("player: a start waiting for the tracks stops the pending retry too", [m.retryTimer.control, m.startAfterInfo], ["stop", 700])

    ' The retry's own start still happens: onRetry runs startSession once, which stops the (already fired) timer.
    playerStage()
    startSession(600)
    onSession(limited)
    onRetry()
    eq("player: the 429's retry asks once", [m.asked.Count(), playerLastStart(), m.retryTimer.control], [2, "600", "stop"])
end sub
