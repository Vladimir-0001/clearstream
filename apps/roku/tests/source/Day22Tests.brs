' Day 22 (clearstream-nas/docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): Who's watching? on Roku,
' the TV web app's rules (apps/tv-web/tests/whos20.test.js "the core rules") with the people kept by the channel, and
' playback-info's day-21 flags (docs/STREAMING.md "Day 21").

sub day22Tests()
    t0 = 1800000000
    ' When it asks.
    eq("d22 idle: nobody chosen", csWhoIdle(invalid, t0), true)
    eq("d22 idle: 29 min keeps, 30 asks", [csWhoIdle({ user: "ana", at: t0 }, t0 + 29 * 60), csWhoIdle({ user: "ana", at: t0 }, t0 + 30 * 60)], [false, true])
    eq("d22 idle: a clock that went back", [csWhoIdle({ user: "ana", at: t0 }, t0 - 120), csWhoIdle({ user: "ana", at: t0 }, t0 - 30)], [true, false])
    eq("d22 still here", [csWhoStillHere({ user: "ana", at: t0 }, "ana", t0 + 300), csWhoStillHere({ user: "ana", at: t0 }, "sam", t0 + 300), csWhoStillHere({ user: "ana", at: t0 }, "", t0)], [true, false, false])
    eq("d22 due: 30 min without a key on Home", csWhoDue({ user: "ana", at: t0 }, 1800, "HomeScreen"), true)
    eq("d22 due: never in the player, nor on its own screens", [csWhoDue({ user: "ana", at: t0 }, 7200, "PlayerScreen"), csWhoDue({ user: "ana", at: t0 }, 7200, "WhosScreen"), csWhoDue({ user: "ana", at: t0 }, 7200, "AddPersonScreen"), csWhoDue({ user: "ana", at: t0 }, 7200, "SignInScreen")], [false, false, false, false])
    eq("d22 due: 29 min, or nobody chosen", [csWhoDue({ user: "ana", at: t0 }, 1799, "TitleScreen"), csWhoDue(invalid, 7200, "HomeScreen")], [false, false])
    ' Review R1: a 2-hour film watched hands-free (no key for 7,200 s; the player kept the use every minute) ends: no
    ' ask 15 s later, as there was before (keys only); 30 minutes after the film, it asks.
    ended = t0 + 7200
    kept = { user: "ana", at: ended - 40 }
    eq("d22 review R1: the film's use counts", csWhoIdleFor(7200, kept, ended + 15), 55)
    eq("d22 review R1: so no ask after a hands-free film", csWhoDue(kept, csWhoIdleFor(7200, kept, ended + 15), "TitleScreen"), false)
    eq("d22 review R1: 30 min after it, it asks", csWhoDue(kept, csWhoIdleFor(9000, kept, ended + 1760), "TitleScreen"), true)
    eq("d22 review R1: a key sooner than the use counts", csWhoIdleFor(5, kept, ended + 15), 5)
    eq("d22 review R1: a clock that went back, or nothing kept: keys", [csWhoIdleFor(7200, kept, ended - 600), csWhoIdleFor(7200, invalid, ended), csWhoIdleFor(7200, { user: "ana" }, ended)], [7200, 7200, 7200])
    eq("d22 review: the player keeps the use every 60 s, not every 15 s", [csWhoPlaySave(kept, ended - 40 + 15), csWhoPlaySave(kept, ended - 40 + 59), csWhoPlaySave(kept, ended + 20), csWhoPlaySave({ user: "ana" }, ended), csWhoPlaySave(invalid, ended)], [false, false, true, true, false])

    ' The tiles.
    people = [{ name: "ana", token: "tA" }, { name: "sam", token: "tS" }]
    t = csWhoTiles(people, "sam", "tS", "ana")
    eq("d22 tiles: link order, the token now is current", t.tiles, [{ current: false, name: "ana", token: "tA" }, { current: true, name: "sam", token: "tS" }])
    eq("d22 tiles: the last person has the focus", t.focus, 0)
    eq("d22 tiles: else the one signed in now", csWhoTiles(people, "sam", "tS", "kim").focus, 1)
    pw = csWhoTiles([{ name: "ana", token: "tA" }], "dad", "", invalid)
    eq("d22 tiles: a password sign-in is offered as itself, last", pw.tiles, [{ current: false, name: "ana", token: "tA" }, { current: true, name: "dad", token: "" }])
    eq("d22 tiles: and has the focus", pw.focus, 1)
    eq("d22 tiles: nobody (the sign-in's case)", csWhoTiles([], "", "", "ana").tiles.Count(), 0)
    eq("d22 tiles: broken entries are left out", csWhoTiles([{ name: "x" }, invalid, { name: "kim", token: "tK" }], "", "", invalid).tiles.Count(), 1)

    ' Adding and dropping people.
    a = csPeopleAdd(people, "ana", "tA2")
    eq("d22 add: a new link of the same account replaces the old, last", a.people, [{ name: "sam", token: "tS" }, { name: "ana", token: "tA2" }])
    eq("d22 add: the old link's session is ended", a.dropped, ["tA"])
    many = []
    for i = 1 to 8
        many.Push({ name: "p" + i.ToStr(), token: "t" + i.ToStr() })
    end for
    b = csPeopleAdd(many, "kim", "tK")
    eq("d22 add: over 8, the longest-linked leaves", [b.people.Count(), b.people[0].name, b.people[7].name, b.dropped], [8, "p2", "kim", ["t1"]])
    eq("d22 add: the same token again is no new link", csPeopleAdd(people, "sam", "tS"), { dropped: [], people: [{ name: "ana", token: "tA" }, { name: "sam", token: "tS" }] })
    eq("d22 drop", csPeopleDrop(people, "tA"), [{ name: "sam", token: "tS" }])

    ' Names.
    eq("d22 names", [csPersonName("sbx-member"), csPersonName("quill"), csPersonName("__kim"), csPersonName("")], ["Sbx member", "Quill", "Kim", ""])
    eq("d22 initials", [csInitialOf("ana"), csInitialOf("__kim"), csInitialOf(""), csInitialOf("9lives")], ["A", "K", "?", "9"])
    eq("d22 words", [csGoneWords("ana"), csSignOutWords("sbx-member"), csSignOutWords("")], ["Ana isn't on this TV any more.", "Takes Sbx member off this TV", "Takes you off this TV"])

    ' The code sign-in's poll.
    eq("d22 poll: approved, with a token", csDevicePollAct(200, { authenticated: true, username: "kim", token: "tK" }), "ok")
    eq("d22 poll: approved without a token is not a sign-in here", csDevicePollAct(200, { authenticated: true, username: "kim" }), "wait")
    eq("d22 poll: the rest", [csDevicePollAct(428, { status: "pending" }), csDevicePollAct(429, invalid), csDevicePollAct(403, invalid), csDevicePollAct(410, invalid), csDevicePollAct(404, invalid), csDevicePollAct(503, { reason: "disk" }), csDevicePollAct(503, { detail: "x" })], ["wait", "wait", "denied", "expired", "expired", "busy", "wait"])

    ' The person's token on every request and on the Video node's subtitle files.
    eq("d22 media header", [csMediaAuthHeader("tK", "cs_session=x"), csMediaAuthHeader("", "cs_session=x"), csMediaAuthHeader(invalid, "cs_session=x")], ["Authorization: Bearer tK", "Cookie: cs_session=x", "Cookie: cs_session=x"])

    ' playback-info's download_unknown: not known is not finished, so an encoder stop is never the copy's damage then.
    frozen = ParseJson("{""mode"":""hls"",""download_unknown"":true,""downloading"":null}")
    eq("d22 unknown: may be downloading", [csMayBeDownloading(frozen), csDownloadUnknown(frozen)], [true, true])
    eq("d22 unknown: a finished film, an older NAS", [csMayBeDownloading(ParseJson("{""mode"":""hls""}")), csDownloadUnknown(ParseJson("{""mode"":""hls"",""download_unknown"":false}")), csMayBeDownloading(invalid)], [false, false, false])
    eq("d22 unknown: a download as before", csMayBeDownloading(ParseJson("{""downloading"":{""fraction"":0.3}}")), true)
    eq("d22 unknown: the words", csEncoderWordsFor(212, frozen), "Your NAS is slow to answer right now. Starting it again at 3:32...")
    eq("d22 unknown: otherwise the day-6 words", csEncoderWordsFor(39.94, ParseJson("{""mode"":""hls""}")), "Your NAS stopped preparing the film. Starting it again at 0:39...")
    ' Twice near one spot while the NAS can't say is not "damaged" (encoderEnded's rule: no earlier stop counts).
    last = 210
    if csMayBeDownloading(frozen) then last = invalid
    eq("d22 unknown: a second stop near the first starts it again (the NAS knows: damaged)", [csEncoderAct(215, last, 1300), csEncoderAct(215, 210, 1300)], ["restart", "damaged"])
end sub
