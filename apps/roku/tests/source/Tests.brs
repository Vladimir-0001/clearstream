' Test runner for brs-node: unit tests of source/Api.brs, then the API client (source/Http.brs) against a real
' local Clearstream server. Run by scripts/test.sh, which packs manifest + source/Api.brs + source/Http.brs +
' this folder into a zip and passes the server with -k server=...,user=...,pass=...
' Output: "PASS name" / "FAIL name: detail" lines and a final "RESULT passed=N failed=M".

sub main(args as dynamic)
    m.passed = 0
    m.failed = 0
    unitTests()
    if args <> invalid and args.server <> invalid and args.server <> "" then
        apiTests(args.server, args.user, args.pass)
    else
        print "SKIP api tests: no server given"
    end if
    print "RESULT passed="; m.passed; " failed="; m.failed
end sub

sub check(name as string, ok as boolean, detail as dynamic)
    if ok then
        m.passed = m.passed + 1
        print "PASS "; name
    else
        m.failed = m.failed + 1
        print "FAIL "; name; ": "; FormatJson(detail)
    end if
end sub

sub eq(name as string, actual as dynamic, expected as dynamic)
    check(name, FormatJson(actual) = FormatJson(expected), { actual: actual, expected: expected })
end sub

' ---------- unit tests (no network) ----------

sub unitTests()
    eq("normalize adds http", csNormalizeServer(" 192.168.1.22:8000/ "), "http://192.168.1.22:8000")
    eq("normalize keeps https", csNormalizeServer("https://Host.ts.net"), "https://Host.ts.net")
    eq("normalize drops web route", csNormalizeServer("https://h.ts.net/#/library"), "https://h.ts.net")
    eq("normalize empty", csNormalizeServer("   "), "")
    eq("join relative", csJoinUrl("http://h:1", "/api/x"), "http://h:1/api/x")
    eq("join absolute", csJoinUrl("http://h:1", "https://img/x.jpg"), "https://img/x.jpg")
    headers = [{ "content-type": "application/json" }, { "set-cookie": "cs_session=abc123; HttpOnly; Path=/; SameSite=strict" }]
    eq("cookie from Set-Cookie", csCookieFromHeaders(headers), "cs_session=abc123")
    eq("deleted cookie ignored", csCookieFromHeaders([{ "Set-Cookie": "cs_session=; Max-Age=0" }]), "")
    eq("no headers", csCookieFromHeaders(invalid), "")
    ' Day 9: over https the server sets __Host-cs_session, and deletes every plain cs_session in the same answer.
    https = [{ "Set-Cookie": "__Host-cs_session=xyz; HttpOnly; Max-Age=43200; Path=/; SameSite=strict; Secure" }, { "Set-Cookie": "cs_session=; Max-Age=0; Path=/; Secure" }, { "Set-Cookie": "cs_session=; Domain=example.ts.net; Max-Age=0; Path=/; Secure" }]
    eq("__Host- cookie over https", csCookieFromHeaders(https), "__Host-cs_session=xyz")
    eq("__Host- wins over a plain one", csCookieFromHeaders([{ "set-cookie": "__Host-cs_session=new; Path=/" }, { "set-cookie": "cs_session=old; Path=/" }]), "__Host-cs_session=new")
    eq("another cookie is not the session", csCookieFromHeaders([{ "set-cookie": "cs_session=abc; Path=/" }, { "set-cookie": "__cf_bm=zz; Path=/" }]), "cs_session=abc")
    eq("stopped for another screen", csStoppedBy(404, [{ "content-type": "application/json" }, { "x-clearstream-stopped": "account" }]), "account")
    eq("stopped, header case", csStoppedBy(404, [{ "X-Clearstream-Stopped": "share" }]), "share")
    eq("plain 404 (old server)", csStoppedBy(404, [{ "content-type": "application/json" }]), "")
    eq("stopped only on 404", csStoppedBy(200, [{ "x-clearstream-stopped": "account" }]), "")
    eq("stopped, no headers", csStoppedBy(404, invalid), "")
    eq("heartbeat path", csBeatPath("abc"), "/api/media/hls/abc/stats?playing=1")
    eq("encoder ended", csEndedBy(404, [{ "content-type": "application/json" }, { "x-clearstream-ended": "encoder" }]), "encoder")
    eq("encoder ended, header case", csEndedBy(404, [{ "X-Clearstream-Ended": "encoder" }]), "encoder")
    eq("encoder ended is no screen stop", csStoppedBy(404, [{ "x-clearstream-ended": "encoder" }]), "")
    eq("screen stop is no encoder end", csEndedBy(404, [{ "x-clearstream-stopped": "account" }]), "")
    eq("encoder ended only on 404", csEndedBy(200, [{ "x-clearstream-ended": "encoder" }]), "")
    eq("encoder ended, no headers", csEndedBy(404, invalid), "")
    eq("encoder first stop", csEncoderAct(45.5, invalid, 5657), "restart")
    eq("encoder second stop near", csEncoderAct(60, 45.5, 5657), "damaged")
    eq("encoder second stop before", csEncoderAct(40, 45.5, 5657), "damaged")
    eq("encoder stop far on", csEncoderAct(76, 45.5, 5657), "restart")
    eq("encoder stop at the end", csEncoderAct(5640, invalid, 5657), "none")
    eq("encoder stop, no length", csEncoderAct(40, invalid, invalid), "restart")
    ' Day-6 review 6: "none" (finished: watched, the next episode) only in the last 30 s, however long the film.
    eq("encoder stop 2 min before a 2 h end", csEncoderAct(7080, invalid, 7200), "restart")
    eq("encoder stop 31 s before a 2 h end", csEncoderAct(7169, invalid, 7200), "restart")
    eq("encoder stop 29 s before a 2 h end", csEncoderAct(7171, invalid, 7200), "none")
    eq("encoder stop, short film before its last 2 %", csEncoderAct(587, invalid, 600), "restart")
    eq("encoder stop, short film's last 2 % (12 s)", csEncoderAct(589, invalid, 600), "none")
    eq("encoder stop 57 s before a 1:34 end", csEncoderAct(5600, invalid, 5657), "restart")
    eq("damaged words, refused", csDamagedWords(51, true), "This copy is damaged around 0:51. Your NAS stopped preparing the film there, and can't convert it from that point.")
    eq("encoder words", csEncoderWords(39.94), "Your NAS stopped preparing the film. Starting it again at 0:39...")
    eq("damaged words", csDamagedWords(53.2), "This copy is damaged around 0:53. Your NAS stopped preparing the film there twice.")
    eq("sound silent", csSoundNote("silent"), "This copy's sound couldn't be read")
    eq("sound other", csSoundNote("other"), "This soundtrack couldn't be read. Playing another one")
    eq("sound readable", csSoundNote(invalid), "")
    eq("sound unknown", csSoundNote("decode"), "")
    ' Day 7 (U6-1 on Roku): the viewer's pause through a server restart, played through the Video node's states.
    paused = false
    for each state in ["buffering", "playing", "paused", "error", "stopped", "buffering"]
        paused = csPauseFlag(paused, state, false)
    end for
    eq("pause kept through an error and a new session", paused, true)
    eq("a restart while paused holds", csSessionStart(paused, false), "hold")
    eq("the held session's first playing keeps the pause", csPauseFlag(paused, "playing", true), true)
    eq("the player's own pause stays the viewer's", csPauseFlag(true, "paused", false), true)
    eq("the viewer's Play clears it", csPauseFlag(true, "playing", false), false)
    eq("a playing film reconnects playing", csSessionStart(csPauseFlag(false, "error", false), false), "play")
    eq("buffering keeps the pause", csPauseFlag(true, "buffering", false), true)
    eq("buffering keeps playing", csPauseFlag(false, "buffering", false), false)
    eq("Skip ahead plays after a pause", csSessionStart(true, true), "play")
    eq("a new viewing plays", csSessionStart(false, false), "play")
    eq("paused words", csPausedWords(192.7), "Ready. Paused at 3:12.")
    ' Day 7: the damage card's report to library health.
    report = csDamageReport(53.9, false, "transcode", "Roku 4800X OS 12.5")
    eq("damage report", [report.event, report.damaged_at, report.trigger, report.reason, report.engine, report.mode], ["damaged", 53, "encoder", "encoder_twice", "roku", "transcode"])
    eq("damage report, refused", csDamageReport(51, true, "", "").reason, "encoder_refused")
    eq("damage report, agent cut", Len(csDamageReport(1, false, "", String(300, "x")).agent), 160)
    eq("time m:ss", csFormatTime(125.4), "2:05")
    eq("time h:mm:ss", csFormatTime(3723), "1:02:03")
    eq("resume inside", csResumePoint(600, 6000), 600)
    eq("resume too early", csResumePoint(4, 6000), 0)
    eq("resume finished", csResumePoint(5800, 6000), 0)
    eq("error 401", csErrorText(401, ""), "Your sign-in has expired. Sign in again.")
    ' Day-7 review: sign-in's 503 in a disk stall says the server's words; any other 503 keeps the busy words.
    disk = "{""detail"":""Your NAS is busy writing to its disk. Try again in a moment."",""reason"":""disk"",""retry_after"":5}"
    eq("error reason", [csErrorReason(disk), csErrorReason("{""detail"":""x""}"), csErrorReason("")], ["disk", "", ""])
    eq("error 503 disk", csErrorText(503, csErrorDetail(disk), csErrorReason(disk)), "Your NAS is busy writing to its disk. Try again in a moment.")
    eq("error 503 busy", csErrorText(503, "Preparing", ""), "The server is busy preparing this. Trying again...")
    eq("error 503 no reason", csErrorText(503, "Preparing"), "The server is busy preparing this. Trying again...")
    ' Day-7 review: a pause while a held session buffers ends the hold, so the next Play plays.
    eq("hold kept while buffering", csStillHolding(true, "buffering"), true)
    eq("hold kept at playing", csStillHolding(true, "playing"), true)
    eq("hold ends at a pause", csStillHolding(true, "paused"), false)
    eq("no hold stays none", csStillHolding(false, "playing"), false)
    ' Day 8: the next episode from the server's /display `next`.
    shown = { title: "Larkspur", subtitle: "S1 · E2", next: { media_id: 13, season: 1, episode: 4, last: 4, title: "Larkspur", subtitle: "S1 · E4 · Part Four" } }
    n = csNextFromDisplay(shown, 12)
    eq("server next", [n.mediaId, n.season, n.episode, n.title], [13, 1, 4, "Part Four"])
    ' Day-8 review: the server's next has no progress here, so the player asks its saved point (-1), not 0:00.
    eq("server next asks its saved point", [n.position = invalid, csNextStartAt(n)], [true, -1])
    eq("listed next resumes", [csNextStartAt({ position: 600, duration: 1800 }), csNextStartAt({ position: 0, duration: 1800 }), csNextStartAt(invalid)], [600, 0, -1])
    eq("server next unnamed", csNextFromDisplay({ next: { media_id: 20, season: 2, episode: 1, subtitle: "S2 · E1" } }, 12).title, "")
    eq("server next none", [csNextFromDisplay({ title: "Larkspur" }, 12) = invalid, csNextFromDisplay({ next: invalid }, 12) = invalid, csNextFromDisplay(invalid, 12) = invalid], [true, true, true])
    eq("server next itself or a special", [csNextFromDisplay({ next: { media_id: 12, season: 1, episode: 3 } }, 12) = invalid, csNextFromDisplay({ next: { media_id: 14, season: 0, episode: 1 } }, 12) = invalid], [true, true])
    ' Day 8: "Play here instead" on the screen limit's card.
    limit = "Your account is already playing on 2 other screens. Playback here stopped when one of them started."
    share = "The NAS converts 2 films at once, and other accounts are using both. Try again when one finishes."
    share2 = "Your library converts 2 films at once, and other accounts are using both. Try again when one finishes."
    eq("taken asked for the screen limit", [csAsksTaken(409, limit), csAsksTaken(409, share), csAsksTaken(409, share2), csAsksTaken(503, limit), csAsksTaken(422, "x")], [true, false, false, false, false])
    taken = "Your other screen (Chrome on Linux) took this screen's place 1 s ago: one account can play on 2 screens at once. Play here instead to stop it there, or watch here once one of your screens stops."
    eq("taken text", [csTakenText({ text: taken, holds: true, ago: 1.2 }), csTakenText({ text: invalid }), csTakenText(invalid), csTakenText([])], [taken, "", "", ""])
    takenClockTests(taken)
    limitTests() ' day 12: the start limit
    playerTests() ' day 12 review: PlayerScreen's retry spot (PlayerTests.brs)
    day14Tests() ' day 14: the screens card asks again, with clock times (Day14Tests.brs)
    day16Tests() ' day 16: next_status and next.episode_title on Up next (Day16Tests.brs)
    day17Tests() ' day 17: next-up cards on Home, next_status on the title page (Day17Tests.brs)
    day17bTests() ' day 17 apps 2: the library's up_next on the title page (Day17bTests.brs)
    day18Tests() ' day 18 apps: Continue by played_at, the airs-on main button, the end at the credits (Day18Tests.brs)
    day19Tests() ' day 19 apps: Up next and the end's save at the server's credits (Day19Tests.brs)
    nativeCreditsTests() ' native credits: asked again near the end until a terminal answer (NativeCreditsTests.brs)
    day22Tests() ' day 22 apps: Who's watching? and playback-info's download_unknown (Day22Tests.brs)
    day23Tests() ' day 23: play through a NAS drop, the rule (Day23Tests.brs)
    day23StartTests() ' and PlayerScreen's own handlers
    day23FlowTests()
    day23ReviewTests() ' review S6: no start before /healthz answers, a 10-minute drop comes back paused
    day40Tests() ' day 40: Roku's trickplay bar gets the server's BIF (Day40Tests.brs)
    bug26Tests() ' bug #26: "Get English subtitles" is not offered as a track (Bug26Tests.brs)
    lostPlaceTests() ' lost place: a failed ask for the saved point never starts at 0:00 (LostPlaceTests.brs)
    solidPlaceTests() ' Solid case 2: Back keeps an unchanged place's time (LostPlaceTests.brs)
    eq("taken words", csTakenWords("Your other screen (Roku) took it.", ""), "Your other screen (Roku) took it.  OK: play here instead · Back: return")
    eq("taken words said", csTakenWords("Took it.", "That didn't work. Try again."), "Took it.  That didn't work. Try again.  OK: play here instead · Back: return")
    eq("take-back starts", [csTakeBackFailed(204, true, ""), csTakeBackFailed(409, false, "No other screen of yours took this screen's place")], ["", ""])
    eq("take-back unreachable", csTakeBackFailed(0, false, csErrorText(0, "")), "Can't reach your NAS. Check this Roku's connection, then try again.")
    eq("take-back server words", csTakeBackFailed(500, false, "Your NAS had a problem."), "Your NAS had a problem.")
    eq("take-back refused", [csTakeBackFailed(403, false, csErrorText(403, "")), csTakeBackFailed(502, false, "")], ["That didn't work. Try again.", "That didn't work. Try again."])
    ' Day 9: a take-back after a 401 keeps this sign-in and says it ended, instead of signing in again into a 409.
    eq("take-back sign-in ended", csTakeBackFailed(401, false, csErrorText(401, "")), "This screen's sign-in has ended, so it can't take its place back. Press Back, then play the film again.")
    eq("take-back keeps its sign-in", [csSignInAgain({ id: "takeback", signInAgain: false }, 401, "pw"), csSignInAgain({ id: "beat" }, 401, "pw"), csSignInAgain({ id: "beat" }, 401, ""), csSignInAgain({ id: "beat" }, 403, "pw"), csSignInAgain(invalid, 401, "pw")], [false, true, false, false, true])
    eq("take-back 401 stays on its screen", [csSignedOutBy({ status: 401, signInAgain: false }), csSignedOutBy({ status: 401, signInAgain: true }), csSignedOutBy({ status: 401 }), csSignedOutBy({ status: 409, signInAgain: true }), csSignedOutBy(invalid)], [false, true, true, false, false])
    ' Day 9: `next: null` (ParseJson keeps the key) is the server's none: no guess from the episode list.
    eq("server says next", [csNextSaid(ParseJson("{""title"":""Larkspur"",""next"":null}")), csNextSaid(ParseJson("{""title"":""Larkspur""}")), csNextSaid(shown), csNextSaid(invalid)], [true, false, true, false])
    eq("server none is no next", csNextFromDisplay(ParseJson("{""title"":""Larkspur"",""next"":null}"), 12) = invalid, true)
    ' Day 9 follow-up (U9-4): the chosen soundtrack goes on by its language, never its place.
    spa = csAudioWant({ index: 1, language: "spa", title: "Español" })
    eq("audio want", [spa.language, spa.title], ["es", "Español"])
    e2 = ParseJson("[{""index"":0,""language"":""spa"",""title"":""Español""},{""index"":1,""language"":""eng"",""title"":""English"",""default"":true}]")
    eq("audio follows its language", csPickAudio(e2, spa), 0)
    eq("audio same title first", csPickAudio([{ index: 0, language: "spa", title: "Latino" }, { index: 1, language: "spa", title: "Español" }], spa), 1)
    eq("audio language default next", csPickAudio([{ index: 0, language: "spa", title: "A" }, { index: 1, language: "spa", title: "B", default: true }], spa), 1)
    eq("audio no commentary for a language", csPickAudio([{ index: 0, language: "eng" }, { index: 1, language: "es", title: "Commentary" }, { index: 2, language: "spa" }], spa), 2)
    eq("audio none", [csPickAudio([{ index: 0, language: "eng" }], spa), csPickAudio([{ index: 0, language: "eng" }], invalid)], [-1, -1])
    eq("audio missing words", csAudioMissing([{ index: 0, language: "eng" }], spa, 0), "This episode has no Spanish audio track. Playing English.")
    eq("audio region is the language", csPickAudio([{ index: 0, language: "en-US" }, { index: 1, language: "es-419" }], spa), 1)
    eq("audio commentary only by title", csPickAudio([{ index: 0, language: "spa", title: "Commentary 2" }], { language: "es", title: "Commentary" }), -1)
    eq("audio missing claims only what it knows", csAudioMissing([{ index: 0, language: "eng" }, { index: 1, language: "und" }], spa, 0), "")
    eq("error detail", csErrorDetail("{""detail"":""Media not found""}"), "Media not found")
    eq("error detail list", csErrorDetail("{""detail"":[{""msg"":""bad""}]}"), "bad")
    eq("hls query", csHlsQuery(83.456, 1, false), "native_vod=true&start=83.45&audio=1")
    eq("hls query hevc", csHlsQuery(0, 0, true), "native_vod=true&start=0&audio=0&hevc=true")
    eq("urlencode", csUrlEncode("Skälvan & co"), "Sk%C3%A4lvan%20%26%20co")
    eq("artwork medium", csArtwork("https://images.metahub.space/poster/small/tt1/img", "medium"), "https://images.metahub.space/poster/medium/tt1/img")
    rows = [{ media: { id: 7, title: "file" }, position: 600, duration: 1800, display: { title: "Larkspur", subtitle: "S1 · E2", kind: "series", title_id: "tt8100002", poster: invalid, backdrop: "b.jpg", season: 1, episode: 2 } }]
    items = csContinueItems(rows)
    eq("continue item", [items[0].action, items[0].mediaId, items[0].title, items[0].subtitle, items[0].season], ["play", 7, "Larkspur", "S1 · E2 · 20 min left", 1])
    ' Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): the show's next episode at 0:00.
    nextRows = [{ media: { id: 8, title: "file" }, position: 0, duration: 1500, display: { title: "Larkspur", subtitle: "S2 E4 · Naranja", kind: "series" }, up_next: { words: "Next: S2 E4 · Naranja", status_words: "" } }]
    nextRows.Push({ media: { id: 9, title: "file" }, position: 300, duration: 1500, display: { title: "Larkspur", subtitle: "S2 E4", kind: "series" }, up_next: { words: "Next: S2 E4", status_words: "Still downloading: 40% so far" } })
    nextItems = csContinueItems(nextRows)
    eq("continue next episode", [nextItems[0].mediaId, nextItems[0].subtitle, nextItems[1].subtitle], [8, "Next: S2 E4 · Naranja", "Next: S2 E4 · Still downloading: 40% so far · 20 min left"])
    inventory = [
        { season: 1, episode: 1, title: "One", status: "ready", media_ids: [11] },
        { season: 1, episode: 2, title: "Two", status: "ready", media_ids: [12] },
        { season: 1, episode: 3, title: "Three", status: "missing", media_ids: [] },
        { season: 2, episode: 1, title: "Four", status: "ready", media_ids: [21] },
        { season: 0, episode: 1, title: "Special", status: "ready", media_ids: [99] }
    ]
    local = [{ media: { id: 11, size: 1 }, position: 1700, duration: 1750 }, { media: { id: 12, size: 1 }, position: 300, duration: 1750 }]
    ready = csReadyEpisodes(inventory, local)
    eq("ready episodes skip missing and specials", ready.Count(), 3)
    eq("seasons", csSeasons(inventory), [1, 2])
    nxt = csNextEpisode(ready, 1, 2)
    eq("next episode crosses season", [nxt.season, nxt.episode, nxt.mediaId], [2, 1, 21])
    check("no next after last", csNextEpisode(ready, 2, 1) = invalid, "")
    primary = csPrimaryPlay("series", ready, local)
    eq("primary resumes half-watched", [primary.season, primary.episode, primary.position], [1, 2, 300])
    done = csReadyEpisodes(inventory, [{ media: { id: 11, size: 1 }, position: 1749, duration: 1750 }])
    primary = csPrimaryPlay("series", done, invalid)
    eq("primary goes to the episode after the last finished", [primary.season, primary.episode], [1, 2])
    film = csPrimaryPlay("movie", [], [{ media: { id: 3, size: 10 }, position: 0, duration: 0 }, { media: { id: 4, size: 50 }, position: 90, duration: 900 }])
    eq("film plays the largest copy", film.mediaId, 4)
    eq("health ok", csHealthWarning({ status: "ok", issues: [] }), "")
    eq("health bad", csHealthWarning({ status: "bad", issues: [{ severity: "bad", message: "Audio stops at 1:02:00" }] }), "Damaged copy: Audio stops at 1:02:00")
    picks = csShape("picks", { for_you: [{ id: "tt0000001", kind: "movie", title: "A", year: "2001", poster: invalid, cast: ["x"] }], explore: [], personalized: true })
    eq("picks shaped on the task thread", [picks.foryou[0].titleId, picks.foryou[0].action, picks.explore.Count(), picks.personalized], ["tt0000001", "title", 0, true])
    eq("audio label", csAudioLabel({ index: 1, title: "", language: "fra", channels: 6 }), "FRA (6 ch)")
    saveLineTests()
end sub

' Day 11 (clearstream-nas/docs/PLAY-NOW.md "Day 11: apps"): progress saves through a stall. Before, every save was its
' own PUT, a failed one was never sent again (m.lastSaved had moved already), and none said when it was seen.
sub saveLineTests()
    ' A stall: the first save hangs, the film plays on (a point every 10 s), then the server fails it.
    line = csSaveLine()
    p1 = csSavePoint(600, 3600, 1000)
    eq("save: the first point goes at once", csSaveOffer(line, p1), p1)
    check("save: one on its way, the next waits", csSaveOffer(line, csSavePoint(610, 3600, 1010)) = invalid, "")
    p3 = csSavePoint(620, 3600, 1020)
    check("save: still one request on its way", csSaveOffer(line, p3) = invalid, "")
    eq("save: the newest point waits (610 replaced)", line.waiting, p3)
    answer = csSaveAnswered(line, false, 0) ' the server didn't answer
    check("save: not taken, nothing goes at once", answer.send = invalid, answer)
    eq("save: tried again after 2 s", answer.retryIn, 2)
    eq("save: the retry's wait sends the newest point", csSaveRetry(line), p3)
    answer = csSaveAnswered(line, false, 503) ' busy (a disk stall)
    eq("save: kept, the wait doubles", [answer.retryIn, line.waiting], [4, p3])
    p4 = csSavePoint(630, 3600, 1030)
    check("save: a point during the wait waits for it", csSaveOffer(line, p4) = invalid, "")
    eq("save: then goes in the kept one's place", csSaveRetry(line), p4)
    answer = csSaveAnswered(line, true, 204)
    check("save: taken, nothing left", answer.send = invalid and answer.retryIn = 0 and line.waiting = invalid, answer)
    eq("save: the server has the newest point", [line.saved, line.failures], [p4, 0])
    ' A failure with nothing newer keeps the point itself (the closing seconds of a stall, a pause).
    line = csSaveLine()
    pause = csSavePoint(1500, 3600, 2000)
    csSaveOffer(line, pause)
    csSaveAnswered(line, false, 400) ' a held request's body cut off by a frozen server
    eq("save: a failed point is sent again", csSaveRetry(line), pause)
    ' Taken, the waiting point goes at once.
    line = csSaveLine()
    csSaveOffer(line, csSavePoint(10, 60, 1))
    csSaveOffer(line, csSavePoint(20, 60, 11))
    eq("save: taken, the waiting one goes next", csSaveAnswered(line, true, 204).send.position, 20)
    ' Refused for good: the file gone (404), not a point it takes (422), signed out (401, sign-in takes over).
    for each status in [404, 422, 401]
        line = csSaveLine()
        csSaveOffer(line, csSavePoint(10, 60, 1))
        answer = csSaveAnswered(line, false, status)
        check("save: " + status.ToStr() + " drops the point", answer.retryIn = 0 and line.waiting = invalid, answer)
    end for
    waits = []
    for failures = 1 to 6
        waits.Push(csSaveBackoff(failures))
    end for
    eq("save: backoff", waits, [2, 4, 8, 16, 30, 30])
    ' observed_at, as Android stamps it (Saves.observedAt, R10-4).
    point = csSavePoint(600, 3600, 1000)
    eq("observed_at: the offset known", csObservedAt(point, 600, 1005), 1600)
    check("observed_at: unknown, a fresh point goes unstamped", csObservedAt(point, invalid, 1030) = invalid, "")
    eq("observed_at: unknown, an older point keeps this Roku's clock", csObservedAt(point, invalid, 1200), 1000)
    eq("save body stamped", csSaveBody(point, -5, 1001), { duration: 3600, observed_at: 995, position: 600 })
    eq("save body unstamped", csSaveBody(point, invalid, 1001), { duration: 3600, position: 600 })
    ' The server's clock from an answer's Date header (2026-11-23 07:05:00 UTC is 1795417500).
    eq("clock from Date", csClockFromHeaders([{ "content-type": "application/json" }, { "date": "Mon, 23 Nov 2026 07:05:00 GMT" }], 1795417000), 500)
    eq("clock from Date, header case, one-digit day", csClockFromHeaders([{ "Date": "Mon, 5 Jan 2026 23:59:59 GMT" }], 1767657600), -1)
    check("clock: no Date", csClockFromHeaders([{ "content-type": "application/json" }], 1) = invalid, "")
    check("clock: a Date that doesn't read", csClockFromHeaders([{ "date": "yesterday" }], 1) = invalid, "")
    check("clock: no headers", csClockFromHeaders(invalid, 1) = invalid, "")
end sub

' ---------- API client against a running server ----------

sub apiTests(server as string, user as string, pass as string)
    bad = csLogin(server, user, pass + "-wrong")
    eq("login rejects a wrong password", [bad.ok, bad.status, bad.error], [false, 401, "That username and password didn't work."])
    unreachable = csLogin("http://127.0.0.1:9", user, pass)
    check("unreachable server in plain words", not unreachable.ok and Instr(1, unreachable.error, "reach") > 0, unreachable)

    login = csLogin(server, user, pass)
    check("login", login.ok, login)
    session = csLoadSession()
    check("session stored in registry", Left(session.cookie, 11) = "cs_session=" and session.csrf <> "" and session.password = pass, { cookieSet: session.cookie <> "" })

    me = csHttp(session, "GET", "/api/auth/session", invalid)
    check("cookie authenticates", me.ok and me.data.authenticated = true, me.data)

    lib = csHttp(session, "GET", "/api/library?sort=recent&page_size=24", invalid)
    check("library", lib.ok and lib.data.items.Count() > 0, lib.status)
    items = csLibraryItems(lib.data.items)
    film = invalid
    series = invalid
    for each it in items
        if it.kind = "movie" then film = it
        if it.kind = "series" then series = it
    end for
    check("library has a film and a show with catalog ids", film <> invalid and series <> invalid and Left(film.titleId, 2) = "tt", items)

    ' Title page data for the film
    avail = csHttp(session, "GET", "/api/entertainment/availability/movie/" + film.titleId, invalid)
    entry = csPrimaryPlay("movie", [], avail.data.local)
    check("film availability has a playable copy", avail.ok and entry <> invalid, avail.status)
    mediaId = entry.mediaId.ToStr()
    warm = csHttp(session, "POST", "/api/media/" + mediaId + "/warm", invalid)
    eq("warm (CSRF POST)", warm.status, 204)
    health = csHttp(session, "GET", "/api/media/" + mediaId + "/health", invalid)
    check("health", health.ok and health.data.status <> invalid, health.data)

    ' Player data
    info = csHttp(session, "GET", "/api/media/" + mediaId + "/playback-info", invalid)
    check("playback-info lists audio tracks", info.ok and info.data.audio.Count() = 2 and info.data.duration > 200, info.data)
    subs = csHttp(session, "GET", "/api/media/" + mediaId + "/subtitles", invalid)
    check("subtitle list", subs.ok and subs.data.Count() = 1, subs.data)
    vtt = csNewTransfer(server + "/api/media/" + mediaId + "/subtitles/" + subs.data[0].id + ".vtt")
    vtt.AddHeader("Cookie", session.cookie)
    text = vtt.GetToString()
    check("subtitle VTT with the session cookie (Video node HttpHeaders)", Left(text, 6) = "WEBVTT" and Instr(1, text, "Hello from the English subtitle") > 0, Left(text, 60))

    clock = CreateObject("roTimespan")
    hls = csHttp(session, "GET", "/api/media/" + mediaId + "/hls?" + csHlsQuery(30, 1, false), invalid)
    sessionMs = clock.TotalMilliseconds()
    check("VOD HLS session", hls.ok and hls.data.timeline = "vod" and Instr(1, hls.data.playlist, "playback_token=") > 0, hls.status)
    print "METRIC hls_session_ms="; sessionMs
    ' The Video node fetches the playlist and fragments with no cookie: the playback token must be enough.
    plain = csNewTransfer(csJoinUrl(server, hls.data.playlist))
    playlist = plain.GetToString()
    check("playlist works without the cookie", Left(playlist, 7) = "#EXTM3U" and Instr(1, playlist, "#EXT-X-ENDLIST") > 0, Left(playlist, 40))
    check("playlist starts at the resume point", Instr(1, playlist, "TIME-OFFSET=30") > 0, "")
    lines = playlist.Split(Chr(10))
    firstSeg = ""
    firstInit = ""
    for each line in lines
        if firstInit = "" and Left(line, 10) = "#EXT-X-MAP" then firstInit = line.Split(Chr(34))[1]
        if firstSeg = "" and Left(line, 3) = "seg" then firstSeg = line
    end for
    base = csJoinUrl(server, "/api/media/hls/" + hls.data.session + "/")
    clock.Mark()
    seg = csNewTransfer(base + firstSeg)
    port = CreateObject("roMessagePort")
    seg.SetMessagePort(port)
    seg.AsyncGetToFile("tmp:/seg.m4s")
    msg = wait(60000, port)
    segMs = clock.TotalMilliseconds()
    fs = CreateObject("roFileSystem")
    stat = fs.Stat("tmp:/seg.m4s")
    size = 0
    if stat <> invalid then size = stat.size
    check("first fragment downloads with the token", type(msg) = "roUrlEvent" and msg.GetResponseCode() = 200 and size > 10000, { code: msg.GetResponseCode(), size: size })
    print "METRIC first_fragment_ms="; segMs; " bytes="; size
    init = csNewTransfer(base + firstInit)
    initText = init.GetToString()
    check("init section", Len(initText) > 0, firstInit)

    stopped = csHttp(session, "DELETE", "/api/media/hls/" + hls.data.session, invalid)
    eq("stop session (CSRF DELETE)", stopped.status, 204)
    ' The Video node sends the cookie (content HttpHeaders): an ended session is then a 404; without the cookie
    ' it is a 401. Either is a Video error, and the player starts a new session at the same point.
    codes = []
    for each cookie in [session.cookie, ""]
        gonePort = CreateObject("roMessagePort")
        gone = csNewTransfer(csJoinUrl(server, hls.data.playlist))
        if cookie <> "" then gone.AddHeader("Cookie", cookie)
        gone.SetMessagePort(gonePort)
        gone.AsyncGetToString()
        goneMsg = wait(15000, gonePort)
        codes.Push(goneMsg.GetResponseCode())
    end for
    eq("ended session: 404 with the cookie, 401 without", codes, [404, 401])

    ' Progress: save, read back, Continue watching
    save = csHttp(session, "PUT", "/api/playback/" + mediaId, { position: 150.5, duration: info.data.duration })
    eq("save progress (CSRF PUT)", save.status, 204)
    back = csHttp(session, "GET", "/api/playback/" + mediaId, invalid)
    check("progress reads back", back.ok and Abs(back.data.position - 150.5) < 0.01, back.data)
    cont = csHttp(session, "GET", "/api/playback", invalid)
    rows = csContinueItems(cont.data)
    found = false
    for each r in rows
        if r.mediaId = entry.mediaId then found = (Abs(r.position - 150.5) < 0.01)
    end for
    check("Continue watching lists it (same row as the web)", found, rows)

    ' My List
    put = csHttp(session, "PUT", "/api/entertainment/watchlist/movie/" + film.titleId, invalid)
    eq("add to My List", put.status, 204)
    list = csHttp(session, "GET", "/api/entertainment/watchlist", invalid)
    ids = []
    for each t in csTitleItems(list.data)
        ids.Push(t.titleId)
    end for
    check("My List has it", FormatJson(ids).Instr(film.titleId) >= 0, ids)
    del = csHttp(session, "DELETE", "/api/entertainment/watchlist/movie/" + film.titleId, invalid)
    eq("remove from My List", del.status, 204)

    ' Series: episodes, next episode
    eps = csHttp(session, "GET", "/api/library/series/" + series.titleId + "/episodes", invalid)
    ready = csReadyEpisodes(eps.data.episodes, invalid)
    check("show has two ready episodes", eps.ok and ready.Count() = 2, ready)
    nxt = csNextEpisode(ready, ready[0].season, ready[0].episode)
    check("next episode after the first", nxt <> invalid and nxt.episode = ready[0].episode + 1, nxt)

    ' Search
    cat = csHttp(session, "GET", "/api/entertainment/catalog?kind=movie&q=" + csUrlEncode("Night of the Living Dead"), invalid)
    check("catalog search", cat.ok and csTitleItems(cat.data.items).Count() > 0, cat.status)
    q = csHttp(session, "GET", "/api/library?page_size=20&q=" + csUrlEncode("larkspur"), invalid)
    check("library search", q.ok and q.data.items.Count() = 1, q.status)

    ' Expired session: the task signs in again with the remembered password and retries once.
    stale = csLoadSession()
    stale.cookie = "cs_session=expired"
    r401 = csHttp(stale, "GET", "/api/playback", invalid)
    eq("expired cookie is a 401", r401.status, 401)
    again = csLogin(stale.server, stale.username, stale.password)
    retry = csHttp(csLoadSession(), "GET", "/api/playback", invalid)
    check("silent re-login then retry", again.ok and retry.ok, retry.status)

    ' Diagnostic line in the server log, as the channel sends at first frame
    session = csLoadSession()
    diag = csHttp(session, "POST", "/api/media/" + mediaId + "/diagnostic", { event: "start", mode: "remux", native: true, engine: "roku", agent: "brs-node test" })
    eq("player diagnostic", diag.status, 204)

    out = csHttp(session, "POST", "/api/auth/logout", invalid)
    eq("sign out", out.status, 204)
end sub

' Day 12 (docs/PLAY-NOW.md "Day 12: apps"): the screens card's "when" and `quiet` as a clock time with a 2-digit hour.
sub takenClockTests(taken as string)
    now = 1728011620 ' 03:13:40 local
    quiet = "Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) took this screen's place just now: one account can play on 2 screens at once. Your NAS hasn't heard from it for 25 s. Play here instead to watch here."
    three = "Your other screen (Roku) took this screen's place 3 minutes ago: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here."
    eq("taken clock: holds", csTakenClock({ text: three, holds: true, ago: 200 }, now, true), "Your other screen (Roku) has had this screen's place since 03:10: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here.")
    eq("taken clock: stopped", csTakenClock({ text: three, holds: false, ago: 200 }, now, true), "Your other screen (Roku) took this screen's place at 03:10: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here.")
    eq("taken clock: 12-hour", csTakenClock({ text: three, holds: false, ago: 200 }, now, false), "Your other screen (Roku) took this screen's place at 03:10 AM: one account can play on 2 screens at once. It has stopped since. Play here instead to watch here.")
    eq("taken clock: quiet", csTakenClock({ text: quiet, holds: true, ago: 0.4, quiet: 25.2 }, now, true), "Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) has had this screen's place since 03:13: one account can play on 2 screens at once. Your NAS hasn't heard from it since 03:13. Play here instead to watch here.")
    eq("taken clock: the day's ends", [csClockAt(300, true), csClockAt(300, false), csClockAt(13 * 3600 + 60, false), csClockAt(-60, true)], ["00:05", "12:05 AM", "01:01 PM", "23:59"])
    eq("taken clock: an older server (no ago) or other words stay", [csTakenClock({ text: taken, holds: true }, now, true), csTakenClock({ text: "Something else 3 minutes ago: x.", ago: 200 }, now, true), csTakenClock({ text: taken, ago: "1" }, now, true), csTakenClock(invalid, now, true)], [taken, "Something else 3 minutes ago: x.", taken, ""])
end sub

' Day 12 (docs/PLAY-NOW.md "Day 12: apps and the start limit"): the NAS's 429 for a 21st event-HLS start in 10 s waits
' Retry-After (1..10 s, 2 without one), and nothing else waits on it (onSession then fails or recovers as before).
sub limitTests()
    eq("limit: Retry-After 3", csLimitWait(429, [{ "content-type": "application/json" }, { "retry-after": "3" }]), 3)
    eq("limit: header case", csLimitWait(429, [{ "Retry-After": "7" }]), 7)
    eq("limit: bounded to 10 s", csLimitWait(429, [{ "retry-after": "60" }]), 10)
    eq("limit: at least 1 s", [csLimitWait(429, [{ "retry-after": "0" }]), csLimitWait(429, [{ "retry-after": "soon" }])], [1, 1])
    eq("limit: no header waits 2 s", [csLimitWait(429, [{ "content-type": "application/json" }]), csLimitWait(429, invalid), csLimitWait(429, [])], [2, 2, 2])
    eq("limit: only a 429 waits", [csLimitWait(503, [{ "retry-after": "5" }]), csLimitWait(200, [{ "retry-after": "5" }]), csLimitWait(409, invalid), csLimitWait(0, [])], [0, 0, 0, 0])
    eq("limit: the words", csSlowDownWords(), "Your NAS asked this screen to slow down. Going on in a moment...")
end sub
