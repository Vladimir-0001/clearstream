sub init()
    m.backdrop = m.top.findNode("backdrop")
    m.titleLabel = m.top.findNode("title")
    m.meta = m.top.findNode("meta")
    m.overview = m.top.findNode("overview")
    m.health = m.top.findNode("health")
    m.note = m.top.findNode("note")
    m.buttonsGroup = m.top.findNode("buttons")
    m.seasonsList = m.top.findNode("seasons")
    m.episodesList = m.top.findNode("episodes")
    m.seasonsList.observeField("itemFocused", "onSeasonFocused")
    m.episodesList.observeField("itemSelected", "onEpisodeSelected")
    m.buttons = []
    m.buttonIndex = 0
    m.zone = "buttons"
    m.saved = false
    m.top.observeField("focusedChild", "onFocusChange")
end sub

sub onParams()
    p = m.top.params
    m.kind = p.kind
    m.titleId = p.titleId
    m.upNext = p.upNext ' day 17 apps 2: the library card's next episode (csLibraryUpNext), for the first answer only
    m.titleLabel.text = csText(p.title)
    m.note.text = "Loading..."
    csRequest("detail", "GET", "/api/entertainment/title/" + m.kind + "/" + m.titleId, invalid)
    csRequest("availability", "GET", "/api/entertainment/availability/" + m.kind + "/" + m.titleId, invalid)
    csRequestShaped("mylist", "GET", "/api/entertainment/watchlist", invalid, "titles")
end sub

function teardown(_params as object) as object
    csStopTasks()
    return {}
end function

' Back from the player: positions changed, so ask again.
function resumed(_params as object) as object
    m.upNext = invalid ' day 17 apps 2: Home's word is older than what was just played: /display decides again
    csRequest("availability", "GET", "/api/entertainment/availability/" + m.kind + "/" + m.titleId, invalid)
    return {}
end function

sub onApiResponse(event as object)
    r = csTakeResponse(event)
    if r.status = 401 then return
    if r.id = "detail" then
        if r.ok then showDetail(r.data) else m.note.text = r.error
    else if r.id = "availability" then
        if r.ok then
            showAvailability(r.data)
        else
            m.note.text = r.error
        end if
    else if r.id = "mylist" then
        m.saved = false
        if r.ok and type(r.data) = "roArray" then
            for each t in r.data
                if t.titleId = m.titleId then m.saved = true
            end for
        end if
        buildButtons()
    else if r.id = "save" or r.id = "unsave" then
        if r.ok then
            m.saved = (r.id = "save")
            csToast(iif(m.saved, "Added to My List.", "Removed from My List."))
        else
            csToast(r.error)
        end if
        buildButtons()
    else if r.id = "display" then
        ' Day 17, item 2: `next_status` for the episode after the last one finished (csTitleMain); on a failure the
        ' episode list's answer stands, without "Checking…".
        m.checking = false
        if r.ok then m.nextDisplay = r.data
        applyMain()
        showMain(invalid)
    else if r.id = "health" then
        if r.ok then m.health.text = csHealthWarning(r.data)
        if m.health.text <> "" then m.note.text = ""
    end if
end sub

sub showDetail(t as object)
    m.detail = t
    m.titleLabel.text = csText(t.title)
    parts = []
    for each value in [csText(t.year), csText(t.runtime), csText(t.rating)]
        if value <> "" then parts.Push(value)
    end for
    if type(t.genres) = "roArray" and t.genres.Count() > 0 then
        g = t.genres[0]
        if t.genres.Count() > 1 then g = g + ", " + t.genres[1]
        parts.Push(g)
    end if
    meta = ""
    for each part in parts
        meta = meta + iif(meta <> "", "  ·  ", "") + part
    end for
    if csText(t.rating) <> "" then meta = meta.Replace(csText(t.rating), csText(t.rating) + " IMDb")
    m.meta.text = meta
    m.overview.text = csText(t.description)
    art = csText(t.backdrop)
    if art = "" then art = csArtwork(t.poster, "medium")
    m.backdrop.uri = art
end sub

sub showAvailability(a as object)
    m.local = a.local
    m.warmed = -1 ' the file warmed for this answer (day 17: /display may change Play's file)
    ' Day 17 apps 2 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps 2"): the library's `up_next` is the server's word on the
    ' next episode: "Play S1 · E4" and its words at once, and no /display (csTitleMain's `ask`).
    m.nextDisplay = csUpNextDisplay(m.upNext)
    m.checking = false
    if m.kind = "series" then
        m.inventory = a.episodes
        m.ready = csReadyEpisodes(a.episodes, a.local)
    else
        m.inventory = invalid
        m.ready = []
    end if
    applyMain()
    ' Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps", item 2): the next episode isn't simply ready, so the last
    ' finished file's /display says where it is (`next_status`): S1 E4 downloading is offered, not S2 E1.
    if m.main.ask then
        m.checking = true
        applyMain()
        csRequest("display", "GET", "/api/media/" + m.main.lastDone.mediaId.ToStr() + "/display", invalid)
    end if
    if m.kind = "series" then showSeasons()
    showMain(a.downloads)
end sub

sub applyMain()
    m.main = csTitleMain(m.kind, m.inventory, m.ready, m.local, m.nextDisplay, m.checking)
    m.primary = m.main.primary
end sub

sub showMain(downloads as dynamic)
    m.note.text = m.main.words
    if m.primary = invalid and m.main.wait = invalid then
        downloading = invalid
        if type(downloads) = "roArray" then
            for each d in downloads
                if d.phase <> "ready" then downloading = d
            end for
        end if
        if downloading <> invalid then
            m.note.text = "Downloading (" + Int(downloading.progress * 100).ToStr() + "%). It can be played here once it is in your library."
        else
            m.note.text = "Not in your library yet. Add it from Clearstream on your phone or computer."
        end if
    else if m.primary <> invalid and m.warmed <> m.primary.mediaId then
        ' Read the start of the file into the NAS's memory before Play, like the web app (app/warmup.py).
        m.warmed = m.primary.mediaId
        csRequest("warm", "POST", "/api/media/" + m.primary.mediaId.ToStr() + "/warm", invalid)
        csRequest("health", "GET", "/api/media/" + m.primary.mediaId.ToStr() + "/health", invalid)
    end if
    buildButtons()
end sub

' ---------- buttons ----------

sub buildButtons()
    m.buttonsGroup.removeChildrenIndex(m.buttonsGroup.getChildCount(), 0)
    m.buttons = []
    if m.primary <> invalid then
        resume = csResumePoint(m.primary.position, m.primary.duration)
        label = "Play"
        if m.kind = "series" then label = "Play " + csEpisodeLabel(m.primary.season, m.primary.episode)
        if resume > 0 then
            label = "Resume " + csFormatTime(resume)
            if m.kind = "series" then label = "Resume " + csEpisodeLabel(m.primary.season, m.primary.episode)
        end if
        m.buttons.Push({ id: "play", text: label })
        if resume > 0 then m.buttons.Push({ id: "restart", text: "Play from start" })
    else if m.main <> invalid and m.main.label <> "" then
        ' Day 17: the next episode, named, with nothing of it to play yet ("Next: S1 · E4 · downloading · 40 %").
        ' Day 18 (item 2): or when it airs ("S2 · E5 airs Mar 4, 2099"), first and focused, with Start over beside it.
        m.buttons.Push({ id: "waiting", text: m.main.label })
        if m.main.start <> invalid then m.buttons.Push({ id: "startover", text: "Start over" })
    end if
    m.buttons.Push({ id: "mylist", text: iif(m.saved, "On My List", "+ My List") })
    x = 0
    for each b in m.buttons
        width = Len(b.text) * 17 + 64
        pill = m.buttonsGroup.createChild("Rectangle")
        pill.width = width
        pill.height = 68
        pill.translation = [x, 0]
        label = m.buttonsGroup.createChild("Label")
        label.text = b.text
        label.width = width
        label.height = 68
        label.horizAlign = "center"
        label.vertAlign = "center"
        label.font = "font:SmallBoldSystemFont"
        label.translation = [x, 0]
        b.pill = pill
        b.label = label
        x = x + width + 20
    end for
    if m.buttonIndex >= m.buttons.Count() then m.buttonIndex = 0
    showButtonFocus()
end sub

sub showButtonFocus()
    for i = 0 to m.buttons.Count() - 1
        b = m.buttons[i]
        on = (m.zone = "buttons" and i = m.buttonIndex)
        b.pill.color = iif(on, "0x5eead4FF", "0x2a2a36FF")
        b.label.color = iif(on, "0x0b0b0fFF", "0xF0F0F4FF")
    end for
end sub

sub pressButton()
    if m.buttons.Count() = 0 then return
    b = m.buttons[m.buttonIndex]
    if b.id = "play" then
        play(m.primary, -1)
    else if b.id = "waiting" then
        csToast(m.main.words) ' day 17: plays nothing; says why
    else if b.id = "restart" then
        play(m.primary, 0)
    else if b.id = "startover" then
        play(m.main.start, 0) ' day 18: the first episode, from its start
    else if b.id = "mylist" then
        path = "/api/entertainment/watchlist/" + m.kind + "/" + m.titleId
        if m.saved then
            csRequest("unsave", "DELETE", path, invalid)
        else
            csRequest("save", "PUT", path, invalid)
        end if
    end if
end sub

' position -1 = resume where the viewer left off.
sub play(entry as object, position as float)
    subtitle = ""
    if m.detail <> invalid then subtitle = csText(m.detail.year)
    title = m.titleLabel.text
    if entry.season <> invalid then
        subtitle = csEpisodeLabel(entry.season, entry.episode)
        if entry.title <> "" then subtitle = subtitle + " · " + entry.title
    end if
    start = position
    if start < 0 then start = csResumePoint(entry.position, entry.duration)
    csOpen("PlayerScreen", {
        mediaId: entry.mediaId, title: title, subtitle: subtitle, position: start, kind: m.kind,
        titleId: m.titleId, season: entry.season, episode: entry.episode, ready: m.ready
    })
end sub

' ---------- seasons and episodes ----------

sub showSeasons()
    seasons = csSeasons(m.inventory)
    if seasons.Count() = 0 then return
    content = CreateObject("roSGNode", "ContentNode")
    for each s in seasons
        node = content.createChild("ContentNode")
        node.title = "Season " + s.ToStr()
        node.addFields({ season: s })
    end for
    keep = m.seasonsList.itemFocused
    m.seasonsList.content = content
    m.seasonsList.visible = true
    m.episodesList.visible = true
    m.seasons = seasons
    focusSeason = 0
    main = mainEpisode()
    if main <> invalid and main.season <> invalid then
        for i = 0 to seasons.Count() - 1
            if seasons[i] = main.season then focusSeason = i
        end for
    end if
    if keep <> invalid and keep >= 0 and keep < seasons.Count() and m.shownSeason <> invalid then focusSeason = keep
    m.seasonsList.jumpToItem = focusSeason
    showEpisodes(seasons[focusSeason])
end sub

' The episode the main button is about: the one it plays, or (day 17) the one it names while that can't play yet.
function mainEpisode() as dynamic
    if m.primary <> invalid then return m.primary
    if m.main <> invalid then return m.main.wait
    return invalid
end function

sub onSeasonFocused()
    if m.seasons = invalid then return
    i = m.seasonsList.itemFocused
    if i >= 0 and i < m.seasons.Count() then showEpisodes(m.seasons[i])
end sub

sub showEpisodes(season as integer)
    m.shownSeason = season
    main = mainEpisode()
    ready = {}
    for each e in m.ready
        ready[e.season.ToStr() + "x" + e.episode.ToStr()] = e
    end for
    words = { missing: "Not in library", downloading: "Downloading", upcoming: "Coming soon", unknown: "Not in library" }
    content = CreateObject("roSGNode", "ContentNode")
    focus = 0
    index = 0
    for each e in m.inventory
        if e.season = season then
            hit = ready[e.season.ToStr() + "x" + e.episode.ToStr()]
            item = { season: e.season, episode: e.episode, title: csText(e.title), overview: csText(e.overview), mediaId: invalid, position: 0, duration: 0, stateText: "" }
            if hit <> invalid then
                item.mediaId = hit.mediaId
                item.position = hit.position
                item.duration = hit.duration
                resume = csResumePoint(hit.position, hit.duration)
                if resume > 0 then
                    item.stateText = csFormatTime(resume) + " watched"
                else if hit.duration > 0 and hit.position >= hit.duration * 0.95 then
                    item.stateText = "Watched"
                end if
            else if words[csText(e.status)] <> invalid then
                item.stateText = words[e.status]
            end if
            if main <> invalid and main.season = e.season and main.episode = e.episode then focus = index
            node = content.createChild("ContentNode")
            node.addFields({ cs: item })
            index = index + 1
        end if
    end for
    m.episodesList.content = content
    m.episodesList.jumpToItem = focus
end sub

sub onEpisodeSelected()
    node = m.episodesList.content.getChild(m.episodesList.itemSelected)
    if node = invalid then return
    e = node.cs
    if e.mediaId = invalid then
        csToast("This episode isn't in your library yet.")
        return
    end if
    play(e, -1)
end sub

sub onFocusChange()
    if m.top.hasFocus() then
        m.zone = "buttons"
        m.buttonsGroup.setFocus(true)
        showButtonFocus()
    end if
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    hasEpisodes = m.seasonsList.visible
    if m.zone = "buttons" then
        if key = "left" and m.buttonIndex > 0 then
            m.buttonIndex = m.buttonIndex - 1
        else if key = "right" and m.buttonIndex < m.buttons.Count() - 1 then
            m.buttonIndex = m.buttonIndex + 1
        else if key = "OK" then
            pressButton()
        else if key = "down" and hasEpisodes then
            m.zone = "episodes"
            m.episodesList.setFocus(true)
        else
            return false
        end if
        showButtonFocus()
        return true
    end if
    if key = "up" then
        m.zone = "buttons"
        m.buttonsGroup.setFocus(true)
        showButtonFocus()
        return true
    else if key = "left" and m.zone = "episodes" then
        m.zone = "seasons"
        m.seasonsList.setFocus(true)
        return true
    else if key = "right" and m.zone = "seasons" then
        m.zone = "episodes"
        m.episodesList.setFocus(true)
        return true
    end if
    return false
end function
