' Day 19 apps (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps"), item 3: Up next and the end's save at the server's
' credits (GET /api/media/ID/credits), asked near the end (again until a terminal answer: NativeCreditsTests.brs); day
' 18's last 25 s when the server has none. PlayerScreen.brs is packed beside this file (scripts/test.sh); Day16Tests.brs's
' stage stands in for its nodes.

' The player at `position` of a 1300 s episode with a next one, the credits not asked yet.
sub day19Stage(position as float)
    day16Stage({ mediaId: 12, season: 1, episode: 4, title: "Four" }) ' ready (no `waits`: csNextWaits)
    m.duration = 1300
    m.position = position
    m.creditsAt = invalid
    m.credits = invalid ' Day16Tests' runs asked for media 7 (the global m); native credits: none asked
end sub

function day19CreditAsks() as integer
    n = 0
    for each a in m.asked
        if a.id = "credits" then n = n + 1
    end for
    return n
end function

sub day19Tests()
    ' The answer.
    eq("d19 credits: start", [csCreditsStart({ start: 1180.5, duration: 1300 }), csCreditsStart(ParseJson("{""start"":1180}"))], [1180.5, 1180])
    eq("d19 credits: none", [csCreditsStart(ParseJson("{""start"":null}")) = invalid, csCreditsStart({ detail: "Not Found" }) = invalid, csCreditsStart(invalid) = invalid, csCreditsStart({ start: "x" }) = invalid], [true, true, true, true])

    ' The web's rule: 10-600 s before the end, not under 85 %, over 120 s; anything else day 18's 25 s.
    eq("d19 left: at the credits", csUpNextLeft(1300, 1180, 25), 120)
    eq("d19 left: no credits", [csUpNextLeft(1300, invalid, 25), csUpNextLeft(invalid, 1180, 25)], [25, 25])
    eq("d19 left: implausible", [csUpNextLeft(1300, 1000, 25), csUpNextLeft(1300, 1295, 25), csUpNextLeft(100, 90, 25), csUpNextLeft(6000, 5300, 25)], [25, 25, 25, 25])

    ' The save: the end once in the credits; the hand-off point mid-episode, and before the credits, as watched.
    left = csUpNextLeft(1300, 1180, 25)
    eq("d19 save: a close in the credits is the end (was 1190)", csWatchPoint(1190, 1300, true, left), 1300)
    eq("d19 save: guards", [csWatchPoint(1170, 1300, true, left), csWatchPoint(600, 1300, true, left), csWatchPoint(1190, 1300, false, left), csWatchPoint(1190, 1300, true, csUpNextLeft(1300, invalid, 25))], [1170, 600, 1190, 1190])

    ' The flow: not asked mid-episode, asked once within 660 s of the end, the card at the credits.
    day19Stage(600)
    checkNext()
    eq("d19 flow: mid-episode, nothing asked", day19CreditAsks(), 0)
    day19Stage(1100)
    checkNext()
    eq("d19 flow: asked near the end", [day19CreditAsks(), m.asked[m.asked.Count() - 1].path, m.nextGroup.visible], [1, "/api/media/7/credits", false])
    m.creditsAt = 1180 ' the answer (onApiResponse "credits")
    m.position = 1190
    checkNext()
    eq("d19 flow: the card at the credits, 110 s left (was none)", [m.nextGroup.visible, m.nextTimer.control, day19CreditAsks()], [true, "start", 1])
    ' No credits found: day 18's 25 s, as before.
    day19Stage(1190)
    checkNext()
    eq("d19 flow guard: no answer yet, no card at 110 s left", m.nextGroup.visible, false)
    m.position = 1280
    checkNext()
    eq("d19 flow guard: the last 25 s", m.nextGroup.visible, true)
    ' A film never asks.
    day19Stage(1100)
    m.p.kind = "movie"
    checkNext()
    eq("d19 flow guard: a film", day19CreditAsks(), 0)
    m.creditsAt = invalid
    m.credits = invalid
end sub
