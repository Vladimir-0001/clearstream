' Day 40 (clearstream-nas/docs/TRICKPLAY.md; the owner: "why no keyframes on 10foot"): Roku's trickplay bar gets the
' server's BIF. PlayerScreen asks trickplay.json once per opening, after the first picture, and sets hdBifUrl and
' fhdBifUrl from a 200; a 202, 404 or anything else leaves the content as it was.

' Stand-in for source/Screen.brs's csRequestOnce (not packed): recorded as csRequest's asks are.
sub csRequestOnce(id as string, method as string, path as string, body as dynamic)
    m.asked.Push({ id: id, method: method, path: path, body: body, once: true })
end sub

sub d40Stage(info as dynamic)
    playerStage()
    m.global = { hevc: false, server: "http://nas:8002" }
    m.info = info
    m.bif = ""
    m.bifAsked = false
    m.video = { content: {} }
end sub

sub day40Tests()
    eq("trickplay wanted", [csTrickplayWanted({ mode: "direct", trickplay: true }), csTrickplayWanted({ mode: "remux" })], [true, true])
    eq("trickplay not wanted", [csTrickplayWanted({ trickplay: false }), csTrickplayWanted({ downloading: { progress: 0.4 } }), csTrickplayWanted(invalid)], [false, false, false])
    index = { interval: 10, width: 320, height: 180, columns: 5, rows: 5, count: 566, sheets: [], bif: "/api/media/7/trickplay/k1/hd.bif" }
    eq("bif from a 200", csTrickplayBif("http://nas:8002", 200, index), "http://nas:8002/api/media/7/trickplay/k1/hd.bif")
    eq("no bif from a 202, 404 or odd answer", [csTrickplayBif("http://nas:8002", 202, { status: "queued" }), csTrickplayBif("http://nas:8002", 404, { detail: "none" }), csTrickplayBif("http://nas:8002", 200, { bif: "hd.bif" }), csTrickplayBif("http://nas:8002", 200, invalid)], ["", "", "", ""])

    ' 200: asked once, without signing in again on a 401; both BIF fields set on the playing content.
    d40Stage({ mode: "direct", trickplay: true })
    askTrickplay()
    askTrickplay()
    eq("asked once per opening", m.asked.Count(), 1)
    eq("the index, keeping the sign-in", [m.asked[0].id, m.asked[0].path, m.asked[0].once], ["trickplay", "/api/media/7/trickplay.json", true])
    onTrickplay({ id: "trickplay", ok: true, status: 200, data: index })
    eq("the trickplay bar's BIF", [m.video.content.hdBifUrl, m.video.content.fhdBifUrl], ["http://nas:8002/api/media/7/trickplay/k1/hd.bif", "http://nas:8002/api/media/7/trickplay/k1/hd.bif"])
    content = {}
    if m.bif <> "" then setBif(content)
    eq("a new session's content keeps it", content.hdBifUrl, "http://nas:8002/api/media/7/trickplay/k1/hd.bif")

    ' 202: nothing changes on the content.
    d40Stage({ mode: "direct" })
    askTrickplay()
    onTrickplay({ id: "trickplay", ok: true, status: 202, data: { status: "queued" } })
    eq("202: no BIF", [m.bif, m.video.content.hdBifUrl = invalid, m.video.content.fhdBifUrl = invalid], ["", true, true])

    ' Not asked for a download or with thumbnails off.
    d40Stage({ mode: "remux", downloading: { progress: 0.3 } })
    askTrickplay()
    d40Stage({ mode: "direct", trickplay: false })
    askTrickplay()
    eq("not asked while downloading or when off", m.asked.Count(), 0)
end sub
