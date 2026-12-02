' Day 14 apps (clearstream-nas/docs/PLAY-NOW.md "Day 14: apps" item 3): the screens card asks the NAS again every 12 s
' while it shows and takes its new words (a screen gone quiet), and says the other screen's sign-in as a clock time.
' PlayerScreen.brs is packed beside this file (scripts/test.sh); its nodes are stood in by plain associative arrays and
' csRequest by PlayerTests.brs's recorder, as playerTests does.

function day14NoFocus(on as boolean) as boolean
    return true
end function

sub day14Stage()
    playerStage()
    m.taking = false
    m.takenSaid = ""
    m.closing = false
    m.spinner = { control: "start", visible: true }
    m.loading = { visible: false, setFocus: day14NoFocus }
    m.takenTimer = { duration: 12, control: "stop" }
end sub

' The asks for /screens/taken made since `from`.
function day14TakenAsks(from as integer) as integer
    n = 0
    for i = from to m.asked.Count() - 1
        if m.asked[i].path = "/api/media/screens/taken" then n = n + 1
    end for
    return n
end function

sub day14Tests()
    now = 1795435155 ' 11:59:15 (local seconds)
    took = "Your other screen (Browser, signed in 1 minute ago) took this screen's place 1 minute ago: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here."
    ' Was "(Browser, signed in 1 minute ago) took this screen's place at 11:58 AM": a relative time beside a clock time.
    ' "1 minute ago" is 60 to 119 s (the server rounds down): its middle, 90 s before 11:59:15, is 11:57.
    eq("d14 card: the sign-in as a clock time", csTakenClock({ text: took, holds: false, ago: 75 }, now, false), "Your other screen (Browser, signed in at 11:57 AM) took this screen's place at 11:58 AM: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here.")
    seconds = "Your other screen (Roku, started 16 s ago) took this screen's place just now: x."
    eq("d14 card: seconds, just now, 24-hour", [csTakenClock({ text: seconds, ago: 1 }, now, true), csSignedInClock("Your other screen (Roku, signed in just now) ", now, true)], ["Your other screen (Roku, started at 11:58) took this screen's place at 11:59: x.", "Your other screen (Roku, signed in at 11:59) "])
    ' Hours and days stay as written; a screen named without a time has none to rewrite.
    eq("d14 card: hours stay", csSignedInClock("Your other screen (Roku, signed in 2 hours ago) ", now, true), "Your other screen (Roku, signed in 2 hours ago) ")
    eq("d14 card: other words stay", [csSignedInClock("Your other screen (Chrome on Linux, was playing Show S1 · E2) ", now, true), csAgoSeconds("3 minutes ago"), csAgoSeconds("x s ago"), csAgoSeconds("ago")], ["Your other screen (Chrome on Linux, was playing Show S1 · E2) ", 210, -1, -1])

    ' csTakenRefreshed: new words, or "" to leave the card as it is.
    shown = csTakenClock({ text: took, ago: 75 }, now, true)
    later = csTakenClock({ text: "Your other screen (Browser, signed in 2 minutes ago) took this screen's place 1 minute ago: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here.", ago: 75 }, now + 12, true)
    eq("d14 refresh: the sign-in's minute moving is the same card", csTakenRefreshed(shown, later), "")
    eq("d14 refresh: none, or the same words: as it is", [csTakenRefreshed(shown, ""), csTakenRefreshed(shown, shown)], ["", ""])
    quiet = "Your other screen (Roku) has had this screen's place since 11:58: one account can play on 2 screens at once. Your NAS hasn't heard from it since 11:59. Play here instead to watch here."
    eq("d14 refresh: new words replace the card's", csTakenRefreshed(shown, quiet), quiet)

    ' The flow: the card asks again 12 s after it shows, and takes the quiet wording when it comes.
    playing = "Your other screen (Roku) has had this screen's place for a while: one account can play on 2 screens at once. It is playing now. Play here instead to stop it there."
    gone = "Your other screen (Roku) has had this screen's place for a while: one account can play on 2 screens at once. Your NAS hasn't heard from it for 25 s. Play here instead to watch here."
    day14Stage()
    startSession(600)
    showTaken(playing, "")
    eq("d14 flow: the card starts the 12 s timer", [m.takenTimer.control, m.takenTimer.duration], ["start", 12])
    before = m.asked.Count()
    onTakenAgain()
    eq("d14 flow: its fire asks /screens/taken again", day14TakenAsks(before), 1)
    onTakenAgainAnswer({ ok: true, status: 200, data: { text: gone } })
    eq("d14 flow: the quiet wording shows", m.loadingStatus.text, csTakenWords(gone, ""))
    eq("d14 flow: and asks again", m.takenTimer.control, "start")

    ' The same words: the card stays and the timer goes on; a failed ask (no answer) changes nothing either.
    m.takenTimer.control = "stop"
    onTakenAgain()
    onTakenAgainAnswer({ ok: true, status: 200, data: { text: gone } })
    eq("d14 flow: same words, asked again later", [m.takenText, m.takenTimer.control], [gone, "start"])
    onTakenAgain()
    onTakenAgainAnswer({ ok: false, status: 0, data: invalid })
    eq("d14 flow: no answer keeps the card", m.takenText, gone)

    ' A failed take-back's words stay through a refresh.
    day14Stage()
    startSession(600)
    showTaken(playing, "That didn't work. Try again.")
    onTakenAgain()
    onTakenAgainAnswer({ ok: true, status: 200, data: { text: gone } })
    eq("d14 flow: the take-back's failure stays", m.loadingStatus.text, csTakenWords(gone, "That didn't work. Try again."))

    ' A take-back press stops the asking; its answer meanwhile changes nothing. A start ends it too.
    day14Stage()
    startSession(600)
    showTaken(playing, "")
    m.taking = true ' takeBack() without its task: the press is on its way
    m.takenTimer.control = "stop"
    before = m.asked.Count()
    onTakenAgain()
    eq("d14 flow: no ask while a take-back is on its way", day14TakenAsks(before), 0)
    m.taking = false
    onTakenAgain()
    startSession(600) ' "Play here instead" worked: the start
    onTakenAgainAnswer({ ok: true, status: 200, data: { text: gone } })
    eq("d14 flow: an answer after a start shows no card", [m.takenText, m.takenTimer.control], ["", "stop"])
end sub
