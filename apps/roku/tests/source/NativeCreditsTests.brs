' Native credits (clearstream-nas/docs/NATIVE-CREDITS.md): the first episode of a Get & play had no credits marker when
' it was asked while the file was still downloading ({"start": null}) or the one request failed: day 19 asked once and
' kept the miss. These pin the rule (csCreditsAskNow, csCreditsTerminal) and PlayerScreen's own askCredits/onCredits,
' with Day19Tests.brs's stage.

' The answer to the last ask, as onApiResponse hands it on (csTakeResponse's r: ok, status, data, path).
sub ncAnswer(ok as boolean, json as string)
    data = invalid
    if json <> "" then data = ParseJson(json)
    status = 0
    if ok then status = 200
    onCredits({ id: "credits", ok: ok, status: status, data: data, path: "/api/media/7/credits" })
end sub

' The last ask started `sec` seconds earlier (this Roku's clock, nowSec).
sub ncBefore(sec as integer)
    m.credits.askedAt = nowSec() - sec
end sub

sub nativeCreditsTests()
    ' The terminal rule: a start, or the server's verdict of none found (a guess key); not {"start": null}, nor a failed
    ' read ({"start": null, "duration": d}).
    eq("nc terminal: found", csCreditsTerminal(ParseJson("{""start"":1180.5,""duration"":1300}")), true)
    eq("nc terminal: none found", [csCreditsTerminal(ParseJson("{""start"":null,""duration"":1300,""guess"":1270}")), csCreditsTerminal(ParseJson("{""start"":null,""duration"":200,""guess"":null}"))], [true, true])
    eq("nc terminal: not known yet", [csCreditsTerminal(ParseJson("{""start"":null}")), csCreditsTerminal(ParseJson("{""start"":null,""duration"":1300}")), csCreditsTerminal(invalid), csCreditsTerminal({ detail: "Not Found" })], [false, false, false, false])

    ' The ask rule.
    c = csCreditsAsks()
    eq("nc rule: the first ask in the last 660 s", [csCreditsAskNow(c, 700, 1000), csCreditsAskNow(c, 660, 1000), csCreditsAskNow(c, 10, 1000)], [false, true, true])
    c = { done: false, asking: false, asks: 1, askedAt: 1000, path: "" }
    eq("nc rule: again a minute on", [csCreditsAskNow(c, 300, 1059), csCreditsAskNow(c, 300, 1060)], [false, true])
    eq("nc rule: not in the last 20 s", [csCreditsAskNow(c, 20, 1100), csCreditsAskNow(c, 21, 1100)], [false, true])
    c.asking = true
    eq("nc rule: one at a time (lost after 120 s)", [csCreditsAskNow(c, 300, 1119), csCreditsAskNow(c, 300, 1120)], [false, true])
    c.asking = false
    c.done = true
    eq("nc rule: done", csCreditsAskNow(c, 300, 2000), false)
    c = { done: false, asking: false, asks: 10, askedAt: 1000, path: "" }
    eq("nc rule: at most 10", csCreditsAskNow(c, 300, 2000), false)

    ' Repro: a first episode still downloading answers {"start": null}; day 19 never asked again (no card at the
    ' credits). Now: asked again a minute on, a dropped request too, until the marker comes.
    day19Stage(1100)
    checkNext()
    eq("nc flow: asked near the end", day19CreditAsks(), 1)
    ncAnswer(true, "{""start"":null}")
    checkNext()
    eq("nc flow: not again at once", [day19CreditAsks(), m.credits.asking, m.credits.done], [1, false, false])
    ncBefore(61)
    checkNext()
    eq("nc flow: again a minute on (was never)", day19CreditAsks(), 2)
    ncAnswer(false, "") ' a network hiccup (ApiTask's status 0)
    ncBefore(61)
    checkNext()
    eq("nc flow: again after a failed ask", day19CreditAsks(), 3)
    ncAnswer(true, "{""start"":null,""duration"":1300}") ' a failed read of the file
    ncBefore(61)
    checkNext()
    eq("nc flow: again after a failed read", [day19CreditAsks(), m.credits.done], [4, false])
    ncAnswer(true, "{""start"":1180,""duration"":1300}")
    eq("nc flow: the marker", [m.creditsAt, m.credits.done], [1180, true])
    ncBefore(61)
    checkNext()
    eq("nc flow: no ask after a terminal answer", day19CreditAsks(), 4)
    m.position = 1190
    checkNext()
    eq("nc flow: the card at the credits", [m.nextGroup.visible, m.nextTimer.control], [true, "start"])

    ' None found: terminal, no more asks, day 18's last 25 s.
    day19Stage(1100)
    checkNext()
    ncAnswer(true, "{""start"":null,""duration"":1300,""guess"":1270}")
    ncBefore(61)
    checkNext()
    eq("nc none found: asked once, no marker", [day19CreditAsks(), m.creditsAt = invalid, m.credits.done], [1, true, true])

    ' One at a time; a late answer (another file's, or with no ask) is dropped.
    day19Stage(1100)
    checkNext()
    ncBefore(61)
    checkNext()
    eq("nc one at a time: none while one is on its way", day19CreditAsks(), 1)
    onCredits({ id: "credits", ok: true, status: 200, data: { start: 1000, duration: 1100 }, path: "/api/media/99/credits" })
    eq("nc late answer: another file's is dropped", [m.creditsAt = invalid, m.credits.asking, m.credits.done], [true, true, false])
    ncBefore(121)
    checkNext()
    eq("nc one at a time: an ask lost 2 minutes is asked again", day19CreditAsks(), 2)
    m.credits = invalid
    ncAnswer(true, "{""start"":1180,""duration"":1300}")
    eq("nc late answer: none asked", m.creditsAt = invalid, true)

    ' Not in the last 20 s, and at most 10 a viewing.
    day19Stage(1100)
    checkNext()
    ncAnswer(true, "{""start"":null}")
    m.position = 1285
    ncBefore(61)
    checkNext()
    eq("nc last 20 s: no retry", day19CreditAsks(), 1)
    day19Stage(700)
    for i = 1 to 15
        checkNext()
        ncAnswer(true, "{""start"":null}")
        ncBefore(61)
    end for
    eq("nc cap: 10 asks", day19CreditAsks(), 10)

    ' A film never asks; the card's own rule is day 19's.
    day19Stage(1100)
    m.p.kind = "movie"
    checkNext()
    eq("nc film: never asked", day19CreditAsks(), 0)
    m.creditsAt = invalid
    m.credits = invalid
end sub
