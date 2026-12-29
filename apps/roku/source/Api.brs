' Pure helpers shared by the tasks, the screens and the tests. Nothing here touches the network,
' the registry or SceneGraph nodes, so tests/ can run every function in brs-node.

' "nas.local:8000" -> "http://nas.local:8000"; drops trailing slashes and any "#/..." route copied from the web app.
function csNormalizeServer(text as string) as string
    s = text.Trim()
    hashAt = Instr(1, s, "#")
    if hashAt > 0 then s = Left(s, hashAt - 1)
    if s = "" then return ""
    lower = LCase(s)
    if Left(lower, 7) <> "http://" and Left(lower, 8) <> "https://" then s = "http://" + s
    while Len(s) > 0 and Right(s, 1) = "/"
        s = Left(s, Len(s) - 1)
    end while
    return s
end function

function csJoinUrl(server as string, path as string) as string
    lower = LCase(path)
    if Left(lower, 7) = "http://" or Left(lower, 8) = "https://" then return path
    if Left(path, 1) <> "/" then path = "/" + path
    return server + path
end function

' The session cookie from a roUrlEvent's GetResponseHeadersArray(): "__Host-cs_session=..." over https (day 9,
' docs/SECURITY.md "Day 9: security"), "cs_session=..." over plain http and from older servers. Cookie attributes
' (Path, HttpOnly, Max-Age...) are dropped; a deleted cookie (empty value) is ignored, and so is any other cookie
' (a proxy's, such as Cloudflare's __cf_bm, would otherwise have been kept as the session). __Host- wins.
function csCookieFromHeaders(headers as object) as string
    if headers = invalid then return ""
    found = ""
    for each header in headers
        for each name in header
            if LCase(name) = "set-cookie" then
                pair = header[name]
                semi = Instr(1, pair, ";")
                if semi > 0 then pair = Left(pair, semi - 1)
                pair = pair.Trim()
                eq = Instr(1, pair, "=")
                if eq > 1 and eq < Len(pair) then
                    key = Left(pair, eq - 1)
                    if key = "__Host-cs_session" then
                        found = pair
                    else if key = "cs_session" and Left(found, 7) <> "__Host-" then
                        found = pair
                    end if
                end if
            end if
        end for
    end for
    return found
end function

' Plain words for an HTTP failure; never shows a raw status unless nothing better is known.
' `reason`: the answer's own "reason" field (csErrorReason). Day-7 review: sign-in's 503 in a disk stall
' ({"detail": ..., "reason": "disk"}) is no film being prepared, so its own words show.
function csErrorText(status as integer, detail as string, reason = "" as string) as string
    if status = 401 then return "Your sign-in has expired. Sign in again."
    if status = 403 then return "The server refused this request. Sign in again and retry."
    if status = 404 then return "That isn't on the server any more."
    if status = 422 and detail <> "" then return detail
    if status = 503 and reason = "disk" and detail <> "" then return detail
    if status = 503 then return "The server is busy preparing this. Trying again..."
    if status <= 0 then return "Can't reach the server. Check that this Roku can reach its address."
    if detail <> "" then return detail
    return "The server had a problem (" + status.ToStr() + "). Try again."
end function

' FastAPI errors are {"detail": "..."} or {"detail": [{"msg": ...}]}.
function csErrorDetail(body as string) as string
    if body = invalid or body = "" then return ""
    data = ParseJson(body)
    if type(data) <> "roAssociativeArray" then return ""
    detail = data.detail
    if type(detail) = "roString" or type(detail) = "String" then return detail
    if type(detail) = "roArray" and detail.Count() > 0 and type(detail[0]) = "roAssociativeArray" then
        if detail[0].msg <> invalid then return detail[0].msg
    end if
    return ""
end function

' The error answer's "reason" field (sign-in's refusals: "disk", "address", ...), or "".
function csErrorReason(body as string) as string
    if body = invalid or body = "" then return ""
    data = ParseJson(body)
    if type(data) <> "roAssociativeArray" then return ""
    reason = data.reason
    if type(reason) = "roString" or type(reason) = "String" then return reason
    return ""
end function

function csFormatTime(seconds as float) as string
    total = Int(seconds)
    if total < 0 then total = 0
    h = Int(total / 3600)
    m = Int((total mod 3600) / 60)
    s = total mod 60
    ss = s.ToStr()
    if s < 10 then ss = "0" + ss
    if h > 0 then
        mm = m.ToStr()
        if m < 10 then mm = "0" + mm
        return h.ToStr() + ":" + mm + ":" + ss
    end if
    return m.ToStr() + ":" + ss
end function

' Same rule as the web app's library: a resume point between 5 s and 95 % of the film.
function csResumePoint(position as dynamic, duration as dynamic) as float
    if position = invalid or duration = invalid then return 0
    p = position * 1.0
    d = duration * 1.0
    if d > 0 and p > 5 and p < d * 0.95 then return p
    return 0
end function

' Lost place (apps/roku/README.md "Lost place"; the web's rule, docs/PHONE-REOPEN.md "Unknown place"): the saved
' point is never guessed. GET /api/playback/ID answers 200 with zeros for a film never played, so only an answer that
' failed leaves the point unknown.
function csSavedKnown(r as dynamic) as boolean
    return r <> invalid and r.ok = true and type(r.data) = "roAssociativeArray"
end function

' The seconds before asking for the saved point again after `tries` failed asks (0 or 1), or -1 after the third
' failure: the card then says so. The wait the server names (Retry-After, any status), else 0.5 s then 1 s; at most 2 s.
function csSavedRetryWait(tries as integer, headers as dynamic) as float
    if tries >= 2 then return -1
    wait = Val(csHeaderNamed(headers, "retry-after"))
    if wait <= 0 then wait = 0.5 * (tries + 1)
    if wait > 2 then wait = 2
    return wait
end function

' The card's words and its choices, in order (the TV app's and the web player's).
function csLostPlaceWords() as object
    return {
        title: "Couldn’t find where you left off",
        text: "Your place is kept. Try again in a moment, or play from the start.",
        choices: ["Play from the start", "Try again", "Close"]
    }
end function

' A header's value by its lower-case name from GetResponseHeadersArray(), or "".
function csHeaderNamed(headers as dynamic, wanted as string) as string
    if type(headers) <> "roArray" then return ""
    for each header in headers
        if type(header) = "roAssociativeArray" then
            for each name in header
                if LCase(name) = wanted then return csText(header[name]).Trim()
            end for
        end if
    end for
    return ""
end function

function csEpisodeLabel(season as dynamic, episode as dynamic) as string
    if season = invalid or episode = invalid then return ""
    return "S" + season.ToStr() + " · E" + episode.ToStr()
end function

function csText(value as dynamic) as string
    if value = invalid then return ""
    t = type(value)
    if t = "roString" or t = "String" then return value
    if t = "roInteger" or t = "Integer" or t = "roFloat" or t = "Float" or t = "Double" or t = "roDouble" or t = "LongInteger" then return value.ToStr()
    return ""
end function

' Catalog artwork comes from images.metahub.space in "small"; TV rows look better with "medium".
function csArtwork(url as dynamic, size as string) as string
    u = csText(url)
    if u = "" then return ""
    return u.Replace("/poster/small/", "/poster/" + size + "/")
end function

' ---------- home rows: every item becomes the same flat shape ----------
' { action: "play"|"title"|"file", kind, titleId, mediaId, title, subtitle, poster, backdrop, description,
'   position, duration, season, episode }

function csContinueItems(rows as object) as object
    items = []
    if type(rows) <> "roArray" then return items
    for each row in rows
        media = row.media
        info = row.display
        if info = invalid then info = {}
        if media <> invalid then
            title = csText(info.title)
            if title = "" then title = csText(media.title)
            line2 = csText(info.subtitle)
            remaining = row.duration - row.position
            ' Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): a show's next episode after one
            ' watched to the end comes at 0:00 with the server's words ("Next: S2 E4 · Title"), and no time left.
            nextUp = row.up_next
            if type(nextUp) = "roAssociativeArray" and csText(nextUp.words) <> "" then
                line2 = csText(nextUp.words)
                if csText(nextUp.status_words) <> "" then line2 = line2 + " · " + csText(nextUp.status_words)
                if row.position <= 0 then remaining = 0
            end if
            if remaining > 60 then line2 = line2 + iif(line2 <> "", " · ", "") + Int(remaining / 60).ToStr() + " min left"
            items.Push({
                action: "play", kind: csText(info.kind), titleId: csText(info.title_id), mediaId: media.id,
                title: title, subtitle: line2, poster: csArtwork(info.poster, "medium"), backdrop: csText(info.backdrop),
                description: "", position: row.position, duration: row.duration,
                season: info.season, episode: info.episode, playedAt: csPlayedAt(row.played_at)
            })
        end if
    end for
    return items
end function

function csPlayedAt(value as dynamic) as float
    if value = invalid then return 0
    t = type(value)
    if t = "roInteger" or t = "Integer" or t = "roFloat" or t = "Float" or t = "Double" or t = "roDouble" or t = "LongInteger" then return value * 1.0
    return 0
end function

' Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps"): GET /api/playback/next-up (docs/EPISODES.md "Day 16: the next
' episode in Continue watching"): a show's next episode after one watched to the end that isn't on the NAS for this
' account. Each entry becomes a "title" card: "Next: S2 E4 · Title · Not in your library yet", which opens the show's title
' page and plays nothing. Its description (the hero's text) says how it gets here (csNextUpNote). An entry with no catalog
' title or no finished episode is left out: there is no page to open.
function csNextUpItems(entries as dynamic) as object
    items = []
    if type(entries) <> "roArray" then return items
    for each e in entries
        if type(e) = "roAssociativeArray" and type(e.title) = "roAssociativeArray" and csText(e.title.id) <> "" and e.after_media_id <> invalid and e.after_media_id <> 0 then
            line2 = csText(e.words)
            if csText(e.status_words) <> "" then line2 = line2 + iif(line2 <> "", " · ", "") + csText(e.status_words)
            name = csText(e.show)
            if name = "" then name = csText(e.title.title)
            backdrop = csText(e.title.backdrop)
            if backdrop = "" and type(e.display) = "roAssociativeArray" then backdrop = csText(e.display.backdrop)
            items.Push({
                action: "title", kind: "series", titleId: csText(e.title.id), mediaId: invalid,
                title: name, subtitle: line2, poster: csArtwork(e.title.poster, "medium"), backdrop: backdrop,
                description: csNextUpNote(e), position: 0, duration: 0, season: e.season, episode: e.episode,
                playedAt: csPlayedAt(e.played_at), nextUp: true, afterMediaId: e.after_media_id
            })
        end if
    end for
    return items
end function

' Day 17: where a next-up episode is (the server's words) and how it gets here, when there is a way. The Roku doesn't
' download (D15-7): a missing episode says where Get & play is, another account's download that it plays here once
' finished, an episode not aired yet only its date.
function csNextUpNote(e as object) as string
    said = csText(e.status_words).Trim()
    how = ""
    if csText(e.state) = "missing" then how = "Get it with Get & play in Static on your phone or computer."
    if csText(e.state) = "downloading" then how = "It plays on this TV once it has finished."
    if how = "" then return said
    if said = "" then return how
    return said + ". " + how
end function

' Day 17: the Continue watching row: the server's points in its order (newest first, one per show), each next-up card
' put by when its episode before ended, a show listed once (as the web's and the TV page's).
' Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 4): the newer of a show's point and its next-up card is
' its card, as on the web (continueCards sorts both by `played_at`, then keeps a show's first). A show's point always won
' before, so an episode left part-watched long ago hid the next one after a later finish. Equal times keep the server's
' order, points first (a stable insertion sort).
function csMergeContinue(points as dynamic, nextUps as dynamic) as object
    sorted = []
    for each list in [points, nextUps]
        if type(list) = "roArray" then
            for each c in list
                if type(c) = "roAssociativeArray" then
                    at = 0
                    while at < sorted.Count() and csPlayedAt(sorted[at].playedAt) >= csPlayedAt(c.playedAt)
                        at = at + 1
                    end while
                    csInsertAt(sorted, at, c)
                end if
            end for
        end if
    end for
    rows = []
    shows = {}
    for each c in sorted
        titleId = ""
        if csText(c.kind) = "series" then titleId = csText(c.titleId) ' next-up cards are "series" too
        if titleId = "" then
            rows.Push(c)
        else if not shows.DoesExist(titleId) then
            shows[titleId] = true
            rows.Push(c)
        end if
    end for
    return rows
end function

' Home's hero line for a card. Day 17: "Resume from" only for a point past 0:00. Day 16's next episode at 0:00 said
' "Next: S2 E4 · Naranja · Resume from 0:00", and nothing of it was watched.
function csHeroMeta(item as object) as string
    meta = item.subtitle
    if item.action = "play" and item.duration > 0 and item.position > 0 then
        meta = meta + iif(meta <> "", " · ", "") + "Resume from " + csFormatTime(item.position)
    end if
    return meta
end function

sub csInsertAt(list as object, at as integer, value as dynamic)
    list.Push(value)
    i = list.Count() - 1
    while i > at
        list[i] = list[i - 1]
        i = i - 1
    end while
    list[at] = value
end sub

function csTitleItems(titles as object) as object
    items = []
    if type(titles) <> "roArray" then return items
    for each t in titles
        if t <> invalid and t.id <> invalid then
            items.Push({
                action: "title", kind: csText(t.kind), titleId: t.id, mediaId: invalid,
                title: csText(t.title), subtitle: csText(t.year), poster: csArtwork(t.poster, "medium"),
                backdrop: csText(t.backdrop), description: csText(t.description), position: 0, duration: 0,
                season: invalid, episode: invalid
            })
        end if
    end for
    return items
end function

' /api/library groups. A group the catalog knows opens its title page; an unknown file plays directly.
function csLibraryItems(groups as object) as object
    items = []
    if type(groups) <> "roArray" then return items
    for each g in groups
        t = g.title
        if t <> invalid and t.id <> invalid then
            items.Push({
                action: "title", kind: csText(g.kind), titleId: t.id, mediaId: invalid,
                title: csText(t.title), subtitle: csText(t.year), poster: csArtwork(t.poster, "medium"),
                backdrop: csText(t.backdrop), description: csText(t.description), position: 0, duration: 0,
                season: invalid, episode: invalid, upNext: csLibraryUpNext(g.resume) ' day 17 apps 2: for the title page
            })
        else if type(g.files) = "roArray" and g.files.Count() > 0 then
            f = g.files[0]
            items.Push({
                action: "play", kind: csText(g.kind), titleId: "", mediaId: f.media.id,
                title: csText(g.name), subtitle: csText(g.year), poster: "", backdrop: "", description: "",
                position: f.position, duration: f.duration, season: invalid, episode: invalid
            })
        end if
    end for
    return items
end function

' Day 17 apps 2 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps 2"): after a finish the server's library `resume` for a
' show is its next episode at 0:00 with `up_next` (docs/EPISODES.md "Day 17: the Library's resume names the next
' episode"), a file this account may play now. The card keeps it as { season, episode, title, state, progress, mediaId }
' for the title page (csUpNextDisplay), else invalid (an older server, a show in progress, a film).
function csLibraryUpNext(resume as dynamic) as dynamic
    if type(resume) <> "roAssociativeArray" or type(resume.up_next) <> "roAssociativeArray" or type(resume.media) <> "roAssociativeArray" then return invalid
    u = resume.up_next
    if u.season = invalid or u.episode = invalid or resume.media.id = invalid then return invalid
    return { season: u.season, episode: u.episode, title: csText(u.episode_title), state: csText(u.state), progress: u.progress, mediaId: resume.media.id }
end function

' Day 17 apps 2: csLibraryUpNext's word as a /display answer (`next_status`) for csTitleMain, so the title page needs no
' /display: csWaitingPrimary takes it only when it names the episode after the last one finished. Invalid: none.
function csUpNextDisplay(upNext as dynamic) as dynamic
    if type(upNext) <> "roAssociativeArray" then return invalid
    state = upNext.state
    if state = "" then state = "ready"
    return { next_status: { season: upNext.season, episode: upNext.episode, title: upNext.title, state: state, media_id: upNext.mediaId, progress: upNext.progress } }
end function

' Compact forms of list responses, made on the Task thread (ApiTask request.shape).
function csShape(shape as string, data as dynamic) as dynamic
    if data = invalid then return invalid
    if shape = "continue" then return csContinueItems(data)
    if shape = "nextup" then return csNextUpItems(data) ' day 17
    if shape = "titles" then return csTitleItems(data)
    if shape = "library" then return csLibraryItems(data.items)
    if shape = "catalog" then return csTitleItems(data.items)
    if shape = "picks" then
        return { foryou: csTitleItems(data.for_you), explore: csTitleItems(data.explore), personalized: data.personalized }
    end if
    return data
end function

' ---------- title page ----------

' Ready episodes of a series in airing order, each with its library file and resume point.
' inventory: availability.episodes; local: availability.local (files with position/duration).
function csReadyEpisodes(inventory as object, local as object) as object
    positions = {}
    if type(local) = "roArray" then
        for each f in local
            positions[f.media.id.ToStr()] = f
        end for
    end if
    ready = []
    if type(inventory) <> "roArray" then return ready
    for each e in inventory
        if e.status = "ready" and type(e.media_ids) = "roArray" and e.media_ids.Count() > 0 and e.season > 0 then
            mediaId = e.media_ids[0]
            f = positions[mediaId.ToStr()]
            position = 0
            duration = 0
            if f <> invalid then
                position = f.position
                duration = f.duration
            end if
            ready.Push({
                season: e.season, episode: e.episode, title: csText(e.title), overview: csText(e.overview),
                mediaId: mediaId, position: position, duration: duration
            })
        end if
    end for
    return ready
end function

function csSeasons(inventory as object) as object
    seen = {}
    seasons = []
    if type(inventory) <> "roArray" then return seasons
    for each e in inventory
        if e.season > 0 and seen[e.season.ToStr()] = invalid then
            seen[e.season.ToStr()] = true
            seasons.Push(e.season)
        end if
    end for
    return seasons
end function

' The next ready episode after (season, episode), or invalid. ready = csReadyEpisodes(...).
' Day 8: the server's next episode on the NAS (/display `next`: {media_id, season, episode, last, title, subtitle};
' docs/EPISODES.md "Day 8: server"), in csNextEpisode's shape; invalid for none, an older server, this same file or a
' special. Its name is the heading's part after "S1 · E3 · ". Day-8 review: its progress is unknown here (position
' invalid), so csNextStartAt has the player ask /api/playback for it, as the TV and Android do: a half-watched next
' episode resumes rather than starting at 0:00.
function csNextFromDisplay(data as dynamic, mediaId as dynamic) as dynamic
    if type(data) <> "roAssociativeArray" then return invalid
    n = data.next
    if type(n) <> "roAssociativeArray" or n.media_id = invalid or n.season = invalid or n.episode = invalid then return invalid
    if n.season <= 0 or (mediaId <> invalid and n.media_id = mediaId) then return invalid
    ' Day 16 (docs/PLAY-NOW.md "Day 16: apps"): the day-15 server sends the name alone (`episode_title`, "" for none).
    ' An older server sends only `subtitle`, cut as on day 8.
    if n.DoesExist("episode_title") and n.episode_title <> invalid then
        name = csText(n.episode_title)
    else
        name = ""
        parts = csText(n.subtitle).Split(" · ")
        for i = 2 to parts.Count() - 1
            if name <> "" then name = name + " · "
            name = name + parts[i]
        end for
    end if
    return { season: n.season, episode: n.episode, title: name, overview: "", mediaId: n.media_id, position: invalid, duration: invalid }
end function

' Day 16 (docs/PLAY-NOW.md "Day 16: apps"): the next episode by /display's `next_status` (the server's day-14 rule,
' app/routers/media.py _next_status; the TV page's and Android's since day 15). `next` is the next finished file, so
' with S1 E4 still downloading it named S2 E1, and Up next skipped an episode about to arrive.
' - "downloading" with `media_id` (this account may play it now): that file, with `downloading` and `progress`. Up next
'   offers it and plays what has arrived (a file still downloading plays as an event session), as the web's does.
' - "downloading" without one (another account's download, or no file indexed yet): `waits`, no `mediaId`. Up next names
'   it and plays nothing (csNextWaits).
' - anything else (ready, missing, upcoming, unknown, or no `next_status`: an older server): csNextFromDisplay.
function csNextFromStatus(data as dynamic, mediaId as dynamic) as dynamic
    if type(data) <> "roAssociativeArray" then return invalid
    s = data.next_status
    if type(s) <> "roAssociativeArray" or csText(s.state) <> "downloading" or s.season = invalid or s.episode = invalid then return csNextFromDisplay(data, mediaId)
    if s.season <= 0 then return csNextFromDisplay(data, mediaId)
    e = { season: s.season, episode: s.episode, title: csText(s.title), overview: "", mediaId: invalid, position: invalid, duration: invalid, progress: s.progress }
    if s.media_id <> invalid and (mediaId = invalid or s.media_id <> mediaId) then
        e.mediaId = s.media_id
        e.downloading = true
    else
        e.waits = true
    end if
    return e
end function

' Day 16: Up next names this episode but has nothing of it to play yet (csNextFromStatus's `waits`).
function csNextWaits(e as dynamic) as boolean
    return type(e) = "roAssociativeArray" and e.DoesExist("waits")
end function

' Day 16: Up next's line under "Next: S1 E4": the episode's name, and for one still downloading how far it is
' ("Four · still downloading (40 %)"). `progress` 0-1 when known.
function csNextName(e as dynamic) as string
    if type(e) <> "roAssociativeArray" then return ""
    name = csText(e.title)
    if not (e.DoesExist("waits") or e.DoesExist("downloading")) then return name
    note = "still downloading"
    p = e.progress
    if p <> invalid then
        if p > 0 and p < 1 then note = note + " (" + Int(p * 100).ToStr() + Chr(160) + "%)"
    end if
    if name = "" then return UCase(Left(note, 1)) + Mid(note, 2)
    return name + " · " + note
end function

' Day 16: Up next's hint for csNextWaits's episode: no countdown and no play, only what happens.
function csNextWaitHint() as string
    return "It plays here once it has finished · Back: keep watching"
end function

' Day 9 (docs/PLAY-NOW.md "Day 9: apps"): did /display say `next` at all, an episode or null? Then the server's rule
' decides, and checkNext offers no guess of its own (csNextEpisode) when csNextFromDisplay found none: `next: null` is
' none on the NAS, or the next one still downloading (docs/EPISODES.md "Day 8: server"). An older server sends no
' `next`: the episode list, as before. ParseJson keeps a JSON null as an invalid value under its key.
function csNextSaid(data as dynamic) as boolean
    return type(data) = "roAssociativeArray" and data.DoesExist("next")
end function

' Day 9 follow-up (docs/PLAY-NOW.md "Day 9 follow-up: apps", user team U9-4): the soundtrack chosen in one episode
' goes on to the next by its language, then its title, never by its place (track 2 of one episode can be another
' language in the next). The TV app's rule (core.js pickAudio, audioMissing). csLanguageTag: ISO 639-1 where known,
' "" for none or "und".
function csLanguageTag(code as dynamic) as string
    c = LCase(csText(code))
    cut = Instr(1, c, "-") ' "en-US" is English
    if cut = 0 then cut = Instr(1, c, "_")
    if cut > 0 then c = Left(c, cut - 1)
    map = { eng: "en", swe: "sv", rus: "ru", fre: "fr", fra: "fr", ger: "de", deu: "de", ita: "it", spa: "es", jpn: "ja", kor: "ko", chi: "zh", zho: "zh", por: "pt", pol: "pl", dut: "nl", nld: "nl", dan: "da", nor: "no", fin: "fi", tur: "tr", hin: "hi", ara: "ar", cze: "cs", ces: "cs", hun: "hu", gre: "el", ell: "el", heb: "he" }
    if map.DoesExist(c) then c = map[c]
    if c = "und" then return ""
    return c
end function

function csLanguageName(tag as string) as string
    names = { en: "English", sv: "Swedish", ru: "Russian", fr: "French", de: "German", it: "Italian", es: "Spanish", ja: "Japanese", ko: "Korean", zh: "Chinese", pt: "Portuguese", pl: "Polish", nl: "Dutch", da: "Danish", no: "Norwegian", fi: "Finnish", tr: "Turkish", hi: "Hindi", ar: "Arabic", cs: "Czech", hu: "Hungarian", el: "Greek", he: "Hebrew" }
    if names.DoesExist(tag) then return names[tag]
    return tag
end function

' { language, title } of the chosen track (a playback-info `audio` entry), or invalid.
function csAudioWant(track as dynamic) as dynamic
    if type(track) <> "roAssociativeArray" then return invalid
    return { language: csLanguageTag(track.language), title: csText(track.title) }
end function

' A JSON true (not a missing key or another type).
function csIsTrue(value as dynamic) as boolean
    t = type(value)
    if t <> "Boolean" and t <> "roBoolean" then return false
    return value
end function

function csIsCommentary(title as dynamic) as boolean
    return Instr(1, LCase(csText(title)), "comment") > 0
end function

' The `index` of the track in `tracks` that answers `want` (csAudioWant), or -1: the web player's rule (app.js
' audioFor, docs/IOS-PLAYBACK.md "Day 9 follow-up"). The same language and title first. A commentary, or a want with
' no language, matches only so (a track with no language, by its title). Else the same language, never a commentary,
' its default track first.
function csPickAudio(tracks as dynamic, want as dynamic) as integer
    if type(want) <> "roAssociativeArray" or type(tracks) <> "roArray" then return -1
    title = LCase(csText(want.title)).Trim()
    lang = csText(want.language)
    same = []
    for each t in tracks
        if csLanguageTag(t.language) = lang then same.Push(t)
    end for
    for each t in same
        if LCase(csText(t.title)).Trim() = title then return t.index
    end for
    if lang = "" or csIsCommentary(want.title) then return -1
    near = []
    for each t in same
        if not csIsCommentary(t.title) then near.Push(t)
    end for
    for each t in near
        if csIsTrue(t.default) then return t.index
    end for
    if near.Count() > 0 then return near[0].index
    return -1
end function

' What the viewer reads when the episode has no track in the chosen language (csPickAudio said -1) and plays track
' `index` instead (the web player's words), or "". Nothing when the track playing is in that language anyway, and
' nothing when a track names no language: it may be the one wanted.
function csAudioMissing(tracks as dynamic, want as dynamic, index as integer) as string
    if type(want) <> "roAssociativeArray" or csText(want.language) = "" or type(tracks) <> "roArray" or tracks.Count() = 0 then return ""
    playing = "its own soundtrack"
    for each t in tracks
        tag = csLanguageTag(t.language)
        if tag = "" then return ""
        if t.index = index then
            if tag = want.language then return ""
            playing = csLanguageName(tag)
        end if
    end for
    return "This episode has no " + csLanguageName(want.language) + " audio track. Playing " + playing + "."
end function

' Where playNext starts episode e: its resume point (csResumePoint) when the episode list knew its progress, else -1,
' PlayerScreen.onParams's "ask the saved point" (csNextFromDisplay's episodes; day-8 review).
function csNextStartAt(e as dynamic) as float
    if type(e) <> "roAssociativeArray" or e.position = invalid then return -1
    return csResumePoint(e.position, e.duration)
end function

function csNextEpisode(ready as object, season as dynamic, episode as dynamic) as dynamic
    if type(ready) <> "roArray" or season = invalid or episode = invalid or season = 0 then return invalid
    best = invalid
    for each e in ready
        later = e.season > season or (e.season = season and e.episode > episode)
        if later then
            if best = invalid then
                best = e
            else if e.season < best.season or (e.season = best.season and e.episode < best.episode) then
                best = e
            end if
        end if
    end for
    return best
end function

' What the main button does on a title page: resume the most recent unfinished episode/film,
' otherwise start the first ready episode (or the film).
function csPrimaryPlay(kind as string, ready as object, local as object) as dynamic
    if kind = "series" then
        if type(ready) <> "roArray" or ready.Count() = 0 then return invalid
        for each e in ready
            if csResumePoint(e.position, e.duration) > 0 then return e
        end for
        ' Nothing half-watched: the first episode after the last one finished, else the first.
        lastDone = invalid
        for each e in ready
            if e.duration > 0 and e.position >= e.duration * 0.95 then lastDone = e
        end for
        if lastDone <> invalid then
            nxt = csNextEpisode(ready, lastDone.season, lastDone.episode)
            if nxt <> invalid then return nxt
        end if
        return ready[0]
    end if
    if type(local) <> "roArray" or local.Count() = 0 then return invalid
    best = local[0]
    for each f in local
        if f.media.size > best.media.size then best = f
    end for
    return { season: invalid, episode: invalid, title: "", overview: "", mediaId: best.media.id, position: best.position, duration: best.duration }
end function

' Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps", item 2): the episode watched to its end last, when nothing is
' half-watched (csPrimaryPlay then goes to the one after it); else invalid. Its file's /display names what comes next.
function csLastDone(ready as dynamic) as dynamic
    if type(ready) <> "roArray" then return invalid
    lastDone = invalid
    for each e in ready
        if csResumePoint(e.position, e.duration) > 0 then return invalid
        if e.duration > 0 and e.position >= e.duration * 0.95 then lastDone = e
    end for
    return lastDone
end function

' Day 17: the show's next regular episode after (season, episode) in its list (availability.episodes), or invalid.
function csNextListed(inventory as dynamic, season as dynamic, episode as dynamic) as dynamic
    if type(inventory) <> "roArray" or season = invalid or episode = invalid then return invalid
    best = invalid
    for each e in inventory
        if e.season <> invalid and e.episode <> invalid and e.season > 0 then
            if e.season > season or (e.season = season and e.episode > episode) then
                if best = invalid then
                    best = e
                else if e.season < best.season or (e.season = best.season and e.episode < best.episode) then
                    best = e
                end if
            end if
        end if
    end for
    return best
end function

' Day 17, item 2: the title page's main button by /display's `next_status`, as the TV page's (core.js waitingTarget)
' and Android's (TitleMain.pick) since day 16 (D15-7). With S1 E1-E3 watched to their ends and S1 E4 still downloading,
' csPrimaryPlay offered S2 E1 (the next ready file), skipping an episode about to arrive. Returns invalid when the next
' episode after `lastDone` is ready, aired-and-not-aired-yet ("upcoming"), or there is none: csPrimaryPlay stands. Else
' { season, episode, title, state, progress, mediaId, instead }:
' - "downloading" with `next_status.media_id` (this account may play it now): `mediaId`, Play opens it;
' - "downloading" without one (another account's, or the server not asked yet: `display` invalid): no `mediaId`, nothing
'   to play: the button names it;
' - "ready" by the server while the list is a minute old: `mediaId`;
' - "missing"/"unknown": `instead`, the next ready episode after it (Play S2 E1, as before), else nothing to play.
function csWaitingPrimary(inventory as dynamic, ready as dynamic, lastDone as dynamic, display as dynamic) as dynamic
    if lastDone = invalid then return invalid
    target = csNextListed(inventory, lastDone.season, lastDone.episode)
    if target = invalid then return invalid
    if type(ready) <> "roArray" then ready = []
    for each e in ready
        if e.season = target.season and e.episode = target.episode then return invalid
    end for
    said = invalid
    if type(display) = "roAssociativeArray" and type(display.next_status) = "roAssociativeArray" then
        s = display.next_status
        if s.season = target.season and s.episode = target.episode then said = s
    end if
    state = csText(target.status)
    if said <> invalid and csText(said.state) <> "" then state = csText(said.state)
    if state = "" then state = "missing"
    w = { season: target.season, episode: target.episode, title: csText(target.title), state: state, progress: invalid, mediaId: invalid, instead: invalid, said: said <> invalid, released: csText(target.released) }
    ' Day 18 (item 2): not aired yet is kept (it returned invalid: "Play S1 · E1"), with its date, for csTitleMain.
    if state = "upcoming" then
        if said <> invalid and csText(said.released) <> "" then w.released = csText(said.released)
        return w
    end if
    if said <> invalid then
        w.progress = said.progress
        if csText(said.title) <> "" then w.title = csText(said.title)
        if (state = "downloading" or state = "ready") and said.media_id <> invalid then w.mediaId = said.media_id
    end if
    if state = "ready" and w.mediaId = invalid then w.state = "missing"
    if w.state = "missing" or w.state = "unknown" then w.instead = csNextEpisode(ready, target.season, target.episode)
    return w
end function

' Day 17: csWaitingPrimary's episode as Play opens it (csPrimaryPlay's shape), or invalid when it plays nothing.
function csWaitingPlay(w as dynamic) as dynamic
    if w = invalid then return invalid
    if w.mediaId <> invalid then return { season: w.season, episode: w.episode, title: w.title, overview: "", mediaId: w.mediaId, position: 0, duration: 0 }
    return w.instead
end function

' Day 17: the main button's label when csWaitingPrimary's episode plays nothing yet ("Next: S1 · E4 · downloading · 40 %").
function csWaitingLabel(w as object) as string
    label = "Next: " + csEpisodeLabel(w.season, w.episode)
    if w.state = "downloading" then
        label = label + " · downloading"
        p = w.progress
        if p <> invalid then
            if p > 0 and p < 1 then label = label + " · " + Int(p * 100).ToStr() + Chr(160) + "%"
        end if
        return label
    end if
    return label + " · not downloaded"
end function

' Day 17: the words under the main button for csWaitingPrimary's answer (the TV page's waitingWords, on the Roku).
' `checking`: /display hasn't answered yet, so a download's "plays once finished" isn't known.
function csWaitingWords(w as dynamic, checking as boolean) as string
    if w = invalid then return ""
    name = csEpisodeLabel(w.season, w.episode)
    if w.state = "ready" then return ""
    if w.state = "downloading" then
        pct = ""
        p = w.progress
        if p <> invalid then
            if p > 0 and p < 1 then pct = " (" + Int(p * 100).ToStr() + Chr(160) + "%)"
        end if
        if w.mediaId <> invalid then return name + " is still downloading to your library" + pct + ". You can watch what has downloaded so far."
        if checking then return name + " is on its way to your library" + pct + ". Checking whether it can play yet..."
        return name + " is on its way to your library" + pct + ". It plays on this TV once it has finished."
    end if
    if w.instead <> invalid then return name + " isn't in your library yet, so Play starts " + csEpisodeLabel(w.instead.season, w.instead.episode) + ", the next one you have."
    return name + " isn't in your library yet. Get it with Get & play in Static on your phone or computer."
end function

' Day 17, item 2: the title page's main button in one place (TitleScreen.brs showMain). `display`: the /display answer
' for `lastDone`'s file, invalid until it comes (`checking` while asked). Returns { primary (what Play opens, or
' invalid), wait (csWaitingPrimary's), lastDone, label (the button when Play opens nothing), words (the note) }.
' `ask`: the page should ask /display for `lastDone` (the next episode isn't simply ready).
' Day 18 (item 2): `start`, set when the next episode hasn't aired: the button beside the main one (Start over: the first
' ready episode, csPrimaryPlay's own start over), and `label` says when the next one airs.
function csTitleMain(kind as string, inventory as dynamic, ready as dynamic, local as dynamic, display as dynamic, checking as boolean) as object
    out = { primary: csPrimaryPlay(kind, ready, local), wait: invalid, lastDone: invalid, label: "", words: "", ask: false, start: invalid }
    if kind <> "series" then return out
    out.lastDone = csLastDone(ready)
    w = csWaitingPrimary(inventory, ready, out.lastDone, display)
    if w = invalid then return out
    out.wait = w
    ' Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 2; the web's U17-10): the episode after the one watched to
    ' the end hasn't aired. The main button said "Play S1 · E1", so one stray OK restarted the show. It now says when the
    ' next one airs and plays nothing (OK says the words, as "Next: …" does); Start over is the deliberate way back. The
    ' list's "upcoming" comes from the server's own rule, so /display isn't asked for it. (A part-watched episode resumes
    ' before any of this: csLastDone is invalid then.)
    if w.state = "upcoming" then
        out.primary = invalid
        if type(ready) = "roArray" and ready.Count() > 0 then out.start = ready[0]
        words = csAirsWords(w.season, w.episode, w.released, csTodayDay())
        out.label = words.label
        out.words = words.said
        if out.start <> invalid then out.words = out.words + " Start over plays the show again from " + csEpisodeLabel(out.start.season, out.start.episode) + "."
        return out
    end if
    ' Day 17 apps 2: nothing to ask when `display` already speaks for the episode (csUpNextDisplay: the library's word).
    out.ask = out.lastDone.mediaId <> invalid and not w.said
    out.primary = csWaitingPlay(w)
    out.words = csWaitingWords(w, checking)
    if out.primary = invalid then out.label = csWaitingLabel(w)
    return out
end function

' Day 18 (item 2): when S`season` E`episode` airs, in the web's words (app.js renderPrimary with fmtDay), in this app's
' episode form: { label: "S2 · E5 airs Mar 4, 2099" (today, tomorrow, in 3 days), said: "S2 · E5 hasn't aired yet: it airs
' on Mar 4, 2099." }. No date, or one already gone by (the server still says it hasn't aired): "hasn't aired yet" alone.
' `released`: "2099-03-04" (a time after it ignored); `today`: this Roku's day (csTodayDay).
function csAirsWords(season as dynamic, episode as dynamic, released as string, today as integer) as object
    name = csEpisodeLabel(season, episode)
    day = ""
    r = CreateObject("roRegex", "^(\d{4})-(\d{2})-(\d{2})", "")
    parts = r.Match(released)
    if parts.Count() = 4 then
        y = Int(Val(parts[1]))
        mo = Int(Val(parts[2]))
        d = Int(Val(parts[3]))
        diff = csEpochDay(y, mo, d) - today
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        if diff = 0 then
            day = "today"
        else if diff = 1 then
            day = "tomorrow"
        else if diff > 1 and diff < 7 then
            day = "in " + diff.ToStr() + " days"
        else if diff >= 7 and mo >= 1 and mo <= 12 then
            day = "on " + months[mo - 1] + " " + d.ToStr() + ", " + y.ToStr()
        end if
    end if
    if day = "" then return { label: name + " hasn't aired yet", said: name + " hasn't aired yet." }
    return { label: name + " airs " + day.Replace("on ", ""), said: name + " hasn't aired yet: it airs " + day + "." }
end function

' Days since 1970-01-01 of a calendar date (the civil-from-days rule; small numbers, unlike AsSeconds past 2038).
function csEpochDay(year as integer, month as integer, day as integer) as integer
    y = year
    if month <= 2 then y = y - 1
    era = y \ 400
    if y < 0 then era = (y - 399) \ 400
    yoe = y - era * 400
    mp = month - 3
    if month <= 2 then mp = month + 9
    doy = (153 * mp + 2) \ 5 + day - 1
    return era * 146097 + yoe * 365 + yoe \ 4 - yoe \ 100 + doy - 719468
end function

' This Roku's date today (its own time zone), as csEpochDay.
function csTodayDay() as integer
    now = CreateObject("roDateTime")
    now.ToLocalTime()
    return csEpochDay(now.GetYear(), now.GetMonth(), now.GetDayOfMonth())
end function

function csHealthWarning(result as object) as string
    if type(result) <> "roAssociativeArray" then return ""
    words = { bad: "Damaged copy", unreadable: "Unreadable copy", warning: "Possible problem" }
    status = csText(result.status)
    if words[status] = invalid then return ""
    detail = ""
    if type(result.issues) = "roArray" then
        for each issue in result.issues
            if issue.severity <> "info" and issue.message <> invalid then
                detail = detail + iif(detail <> "", " · ", "") + issue.message
            end if
        end for
    end if
    if detail = "" then return words[status]
    return words[status] + ": " + detail
end function

' ---------- player ----------

function csAudioLabel(track as object) as string
    label = csText(track.title)
    lang = csText(track.language)
    if label = "" then label = UCase(lang)
    if label = "" then label = "Track " + (track.index + 1).ToStr()
    channels = track.channels
    if channels <> invalid and channels > 2 then label = label + " (" + channels.ToStr() + " ch)"
    return label
end function

' A session the server stopped for another screen (day 3, PT-3) still answers 404, with X-Clearstream-Stopped:
' "account" (another screen of this account started) or "share" (another account needed this conversion). Returns
' that reason from an answer's status and GetResponseHeadersArray(), or "" (a plain end, or a server before day 3).
function csStoppedBy(status as integer, headers as object) as string
    return csHeader404(status, headers, "x-clearstream-stopped")
end function

' Day 6: a session whose encoder stopped with an error after writing part of the film (day 5's server: a damaged
' spot, a killed or out-of-memory ffmpeg) answers 404 with X-Clearstream-Ended: "encoder". "" otherwise (a plain end,
' another screen's stop, a server before day 5).
function csEndedBy(status as integer, headers as object) as string
    return csHeader404(status, headers, "x-clearstream-ended")
end function

' Day 12 (clearstream-nas/docs/PLAY-NOW.md "Day 12: apps and the start limit"): the NAS starts at most 20 event-HLS
' sessions per sign-in in 10 s; the 21st /hls ask gets 429 with Retry-After, and nothing was started or stopped. The
' Roku asks native VOD, which the limit doesn't count, but a file still downloading plays as an event session, which
' it does, and a 429 failed the film (onSession's fail). The seconds to wait before asking again: Retry-After within
' 1..10 (a broken header never holds the film long), 2 without one; 0 for any other answer.
function csLimitWait(status as integer, headers as object) as integer
    if status <> 429 then return 0
    text = ""
    if headers <> invalid then
        for each header in headers
            for each name in header
                if LCase(name) = "retry-after" then text = csText(header[name]).Trim()
            end for
        end for
    end if
    if text = "" then return 2
    wait = Int(Val(text))
    if wait < 1 then return 1
    if wait > 10 then return 10
    return wait
end function

' The words while that wait runs (the web player's and the TV's).
function csSlowDownWords() as string
    return "Your NAS asked this screen to slow down. Going on in a moment..."
end function

' A header (lower-case name) of a 404's GetResponseHeadersArray(), or "".
function csHeader404(status as integer, headers as object, wanted as string) as string
    if status <> 404 or headers = invalid then return ""
    for each header in headers
        for each name in header
            if LCase(name) = wanted then return csText(header[name]).Trim()
        end for
    end for
    return ""
end function

' What to do when its encoder stopped (day 6), as the web player: "restart" once at the spot; "damaged" for a second
' stop within 30 s of film of the last one (`last`: invalid when none); "none" in the film's last max(10 s, 2 %): it
' ends there. The Roku's Video node shows no spot, so `spot` is where the picture stopped. Day-6 review 6: "none"
' ends the film here (finished: watched, the next episode), so at most its last 30 s: 2 % of a 2-hour film was 144 s
' left out and marked watched. Further from the end it starts again once.
function csEncoderAct(spot as float, last as dynamic, duration as dynamic) as string
    if duration <> invalid and duration > 0 and spot >= duration - csMin(30, csMax(10, duration * 0.02)) then return "none"
    if last <> invalid and Abs(spot - last) < 30 then return "damaged"
    return "restart"
end function

function csMax(a as float, b as float) as float
    if a > b then return a
    return b
end function

function csMin(a as float, b as float) as float
    if a < b then return a
    return b
end function

' The words while it starts again. The Roku can't tell where the encoder stopped (its player buffers ahead and shows
' no headers), only where the film starts again.
function csEncoderWords(at as float) as string
    return "Your NAS stopped preparing the film. Starting it again at " + csFormatTime(at) + "..."
end function

' `refused` (day-6 review 4): one stop, and the start again there answered 422 (the NAS can't convert it from there).
function csDamagedWords(spot as float, refused = false as boolean) as string
    if refused then return "This copy is damaged around " + csFormatTime(spot) + ". Your NAS stopped preparing the film there, and can't convert it from that point."
    return "This copy is damaged around " + csFormatTime(spot) + ". Your NAS stopped preparing the film there twice."
end function

' The conversion couldn't read this copy's sound (day 5's server: "other" plays the file's next soundtrack, "silent"
' a silent one), from the /hls answer's or /stats' `audio`. "" for anything else.
function csSoundNote(value as dynamic) as string
    v = csText(value)
    if v = "silent" then return "This copy's sound couldn't be read"
    if v = "other" then return "This soundtrack couldn't be read. Playing another one"
    return ""
end function

' Day 7 (U6-1 on Roku): the viewer's pause, kept through every new session of a viewing (a reconnect, another
' screen, its encoder stopping, a soundtrack change). The Video node handles the remote's Play/Pause itself, so its
' state is the only signal: "paused" is the viewer's (the player never pauses the node except below), "playing"
' clears it, unless `holding`: the player's own pause on a new session's first "playing" is on its way. Every other
' state ("buffering", "error", "stopped" for a new session) keeps the flag as it was.
function csPauseFlag(paused as boolean, state as string, holding as boolean) as boolean
    if state = "paused" then return true
    if state = "playing" and not holding then return false
    return paused
end function

' Day-7 review: is a held session (csSessionStart "hold") still to pause itself on its first "playing"? Not after a
' "paused": the viewer paused it while it buffered, so their next Play must play, not be paused again.
function csStillHolding(holding as boolean, state as string) as boolean
    return holding and state <> "paused"
end function

' How a new session starts: "play", or "hold" (play, then pause on its first "playing": the viewer's pause kept).
' `chose` is the viewer choosing to go on (Skip ahead on the damage card): that plays.
function csSessionStart(paused as boolean, chose as boolean) as string
    if paused and not chose then return "hold"
    return "play"
end function

' Day 7: the damage card's report to library health (POST /api/media/{id}/diagnostic, the server's PlaybackDiagnostic),
' as the web player's reportDamaged: the card's spot in whole seconds (the clock it shows), trigger "encoder".
function csDamageReport(spot as float, refused as boolean, mode as string, agent as string) as object
    at = Int(spot)
    if at < 0 then at = 0
    return {
        event: "damaged", damaged_at: at, trigger: "encoder", reason: iif(refused, "encoder_refused", "encoder_twice"),
        mode: mode, native: true, engine: "roku", greedy: false, position: spot, agent: Left(agent, 160)
    }
end function

' The words on a new session held paused (as the TV app's day-6 "Ready. Paused at 3:12.").
function csPausedWords(at as float) as string
    return "Ready. Paused at " + csFormatTime(at) + "."
end function

' Day 8 (docs/PLAY-NOW.md "Day 8: apps"; the web player's card since day 7): the screen limit's 409 was a dead end
' ("Your account is already playing on 2 other screens..." for 10 minutes). The server names the screen that took this
' one's place (/api/media/screens/taken), and "Play here instead" takes it back (/api/media/screens/take-back). Only the
' viewer's press asks for it. A refused start worth asking about: the screen limit, not another account's conversion
' ("Your library converts 2 films at once, ...", before round 4 "The NAS converts"), which has no screen of this account to take back from.
function csAsksTaken(status as integer, detail as string) as boolean
    if status <> 409 then return false
    share = Left(detail, 17) = "The NAS converts " or Left(detail, 22) = "Your library converts "
    return not (share and Instr(1, detail, " films at once") > 0)
end function

' The card's words from the /screens/taken answer, or "" (none recorded, an older server, a failed ask).
function csTakenText(data as dynamic) as string
    if type(data) <> "roAssociativeArray" then return ""
    return csText(data.text)
end function

' Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's takenWords, docs/IOS-PLAYBACK.md "Day 11: player 3"
' items 2 and 3): the card showed the server's "took this screen's place 3 minutes ago" and "Your NAS hasn't heard from
' it for 25 s", true only when the card was asked for; the card can stay for minutes. The "when" becomes this Roku's
' clock time with a 2-digit hour ("03:10", or "03:10 AM" on a 12-hour Roku: never a film's "3:10"), from the answer's
' `ago` and `quiet`: a screen that still holds the place "has had this screen's place since 03:10", one that stopped
' "took this screen's place at 03:10", a quiet one "Your NAS hasn't heard from it since 03:09". Words of another
' shape, or no `ago` (an older server), stay as written. `localNow`: this Roku's local time in seconds (roDateTime
' after ToLocalTime); `h24`: its clock format.
function csTakenClock(data as dynamic, localNow as integer, h24 as boolean) as string
    text = csTakenText(data)
    if text = "" then return ""
    ago = csSeconds(data.ago)
    if ago < 0 then return text
    lead = "took this screen's place "
    i = Instr(1, text, lead)
    if i = 0 then return text
    j = Instr(i + Len(lead), text, ":")
    if j = 0 then return text
    said = Mid(text, i + Len(lead), j - i - Len(lead))
    if not (said = "just now" or (csStartsWithDigit(said) and Right(said, 4) = " ago")) then return text
    at = csClockAt(localNow - Int(ago), h24)
    who = csSignedInClock(Left(text, i - 1), localNow, h24) ' day 14: "(Browser, signed in at 11:57 AM)"
    if csIsTrue(data.holds) then
        out = who + "has had this screen's place since " + at + Mid(text, j)
    else
        out = who + lead + "at " + at + Mid(text, j)
    end if
    quiet = csSeconds(data.quiet)
    qlead = "Your NAS hasn't heard from it "
    k = Instr(1, out, qlead + "for ")
    if quiet < 0 or k = 0 then return out
    e = Instr(k + Len(qlead) + 4, out, ".")
    if e = 0 then return out
    span = Mid(out, k + Len(qlead) + 4, e - k - Len(qlead) - 4)
    if not (span = "under a minute" or csStartsWithDigit(span)) then return out
    return Left(out, k - 1) + qlead + "since " + csClockAt(localNow - Int(quiet), h24) + Mid(out, e)
end function

' Day 14 (docs/PLAY-NOW.md "Day 14: apps" item 3; Android's and the web's D13-17 rule): the card said "(Browser,
' signed in 1 minute ago) took this screen's place at 11:58 AM", a relative time beside a clock time. `who` (the words
' before "took this screen's place") with its sign-in or start time as a clock time: "N s ago" is exact, "N minutes ago"
' is N to N+1 minutes (the server rounds down), so the middle of that minute; "just now" is now. Hours and days stay as
' written (a clock with minutes can't say them), as do words of another shape.
function csSignedInClock(who as string, localNow as integer, h24 as boolean) as string
    for each lead in [", signed in ", ", started "]
        i = Instr(1, who, lead)
        if i > 0 then
            s = i + Len(lead)
            e = Instr(s, who, ")")
            if e = 0 then return who
            ago = csAgoSeconds(Mid(who, s, e - s))
            if ago < 0 then return who
            return Left(who, s - 1) + "at " + csClockAt(localNow - ago, h24) + Mid(who, e)
        end if
    end for
    return who
end function

' The server's "just now", "16 s ago" or "3 minutes ago" in seconds (a minute's middle), or -1 for other words.
function csAgoSeconds(said as string) as integer
    if said = "just now" then return 0
    if Len(said) < 6 or Right(said, 4) <> " ago" then return -1
    body = Left(said, Len(said) - 4)
    sp = Instr(1, body, " ")
    if sp < 2 then return -1
    num = Left(body, sp - 1)
    n = Int(Val(num))
    if n.ToStr() <> num then return -1
    unit = Mid(body, sp + 1)
    if unit = "s" then return n
    if unit = "minute" or unit = "minutes" then return n * 60 + 30
    return -1
end function

' Day 14 (docs/PLAY-NOW.md "Day 14: apps" item 3; the web's U12-6 takenAgain, Android's ScreensCard.refreshed): the
' card showed the NAS's answer from when it came up, so a screen that went quiet or stopped while it showed was still
' "playing... Play here instead to stop it there" minutes later. While it shows, the card asks again every 12 s
' (PlayerScreen's takenTimer). The new words for the card `shown`, or "" to leave it as it is: no words (no screen holds
' this one's place any more, or no answer), the same words, or words that differ only in the sign-in's clock time
' ("1 minute ago" then "2 minutes ago" can move that minute's middle by a minute).
function csTakenRefreshed(shown as string, words as string) as string
    if words = "" or words = shown then return ""
    if csSignedAtBlank(words) = csSignedAtBlank(shown) then return ""
    return words
end function

' `text` with its sign-in clock time left out (", signed in at 11:57 AM)" -> ", signed in at )").
function csSignedAtBlank(text as string) as string
    for each lead in [", signed in at ", ", started at "]
        i = Instr(1, text, lead)
        if i > 0 then
            e = Instr(i + Len(lead), text, ")")
            if e > 0 then return Left(text, i + Len(lead) - 1) + Mid(text, e)
        end if
    end for
    return text
end function

' A JSON number of seconds, or -1 (missing, another type, negative).
function csSeconds(value as dynamic) as float
    t = type(value)
    if t <> "roInteger" and t <> "Integer" and t <> "roFloat" and t <> "Float" and t <> "Double" and t <> "roDouble" and t <> "LongInteger" then return -1
    if value < 0 then return -1
    return value * 1.0
end function

function csStartsWithDigit(text as string) as boolean
    return Len(text) > 0 and Instr(1, "0123456789", Left(text, 1)) > 0
end function

' A clock time with a 2-digit hour: "03:10" (24-hour) or "03:10 AM" (12-hour), from local seconds since 1970.
function csClockAt(localSec as integer, h24 as boolean) as string
    day = localSec mod 86400
    if day < 0 then day = day + 86400
    hours = Int(day / 3600)
    minutes = Int((day mod 3600) / 60)
    suffix = ""
    if not h24 then
        suffix = " AM"
        if hours >= 12 then suffix = " PM"
        hours = hours mod 12
        if hours = 0 then hours = 12
    end if
    return Right("0" + hours.ToStr(), 2) + ":" + Right("0" + minutes.ToStr(), 2) + suffix
end function

' The card: the server's words, why the last press didn't work (`said`), and the keys.
function csTakenWords(text as string, said as string) as string
    out = text
    if said <> "" then out = out + "  " + said
    return out + "  OK: play here instead · Back: return"
end function

' A take-back's answer: "" to start (it worked, or 409: no screen holds this one's place any more, so the start shows
' its own answer), else why it didn't work.
' Day 9: the ask keeps the card's sign-in (csSignInAgain), so an ended one (401) is said, as Android says it. A new
' sign-in would get 409 (the server keeps the place for the sign-in that lost it) and start into the plain limit.
function csTakeBackFailed(status as integer, ok as boolean, errorText as string) as string
    if ok or status = 409 then return ""
    if status <= 0 then return "Can't reach your NAS. Check this Roku's connection, then try again."
    if status = 401 then return "This screen's sign-in has ended, so it can't take its place back. Press Back, then play the film again."
    if errorText <> "" and status <> 401 and status <> 403 then return errorText
    return "That didn't work. Try again."
end function

' Day 9: may ApiTask answer a 401 by signing in again with the remembered password and asking once more? Every
' request may, except one sent with `signInAgain: false` (csRequestOnce): the take-back, whose place belongs to the
' sign-in that lost it.
function csSignInAgain(request as dynamic, status as integer, password as dynamic) as boolean
    if status <> 401 or password = invalid or password = "" then return false
    if type(request) <> "roAssociativeArray" then return true
    return not csIsFalse(request.signInAgain)
end function

' True only for a boolean false (invalid, a missing field, is not false).
function csIsFalse(value as dynamic) as boolean
    t = type(value)
    if t <> "Boolean" and t <> "roBoolean" then return false
    return not value
end function

' Day 9: does this answer mean the Roku is signed out (csTakeResponse then opens sign-in)? A 401 after the task's own
' sign-in again (or with none remembered), but not one the request kept for itself (`signInAgain: false`): its screen
' says what happened.
function csSignedOutBy(response as dynamic) as boolean
    if type(response) <> "roAssociativeArray" or response.status <> 401 then return false
    return not csIsFalse(response.signInAgain)
end function

' The playing heartbeat (day 3): /stats with playing=1 counts this screen as watching on the server.
function csBeatPath(session as string) as string
    return "/api/media/hls/" + session + "/stats?playing=1"
end function

' ---------- progress saves (day 11; clearstream-nas/docs/PLAY-NOW.md "Day 11: apps") ----------
' saveProgress moved m.lastSaved before the server answered and never sent a failed point again, so in a stall the
' saves were dropped. Each save was also its own request (several on their way at once, landing in any order) with no
' `observed_at`, so the server stamped each one as it ran it and an older point could win. Now Android's rules
' (SaveLine, D10-1; Unsent.keepAfter, D9-3; Saves.observedAt, R10-4): one save on its way at a time; the newest point
' waits, and a newer one replaces it; a point the server didn't take is kept and sent again after a backoff
' (2, 4, 8, 16, then 30 s); and every save says when it was seen.

' The line's state (one per player screen): the point on its way (`flight`), the newest point waiting, the failures
' in a row, whether a retry's wait runs, and the last point the server took (`saved`).
function csSaveLine() as object
    return { flight: invalid, waiting: invalid, failures: 0, retrying: false, saved: invalid }
end function

' Where the film was (seconds) and when this Roku saw it (`at`: its clock, whole seconds since 1970).
' Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 3): the point a save sends. Once the player's Up next card
' is due (an episode of 120 s or more with a next one, its last `left` seconds: PlayerScreen's checkNext) the episode is
' watched, so the save is its end, as the web player's watchPoint at the credits: a close in the card counts as finished
' without the server moving the point (docs/EPISODES.md "Day 17: finished at the credits"). Never before 85 % of the
' runtime (the server's FINISH_FLOOR). Anywhere else, the point as watched.
' Day 19 (item 3): `left` is csUpNextLeft's (the server's credits when it has them).
function csWatchPoint(position as float, duration as float, hasNext as boolean, left as float) as float
    if position > duration then position = duration
    if hasNext and duration >= 120 and duration - position <= left and position >= duration * 0.85 then return duration
    return position
end function

' Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 3): how long before the end the Up next card comes. At
' the server's credits (GET /api/media/ID/credits `start`, csCreditsStart) by the web's rule (app.js upNextFrom; the
' server's playback.py CREDITS_MIN_LEFT, CREDITS_MAX_LEFT, UP_NEXT_MIN_RUNTIME): an episode over 120 s whose credits
' start 10 to 600 s before its end, not before 85 % of it. Otherwise `left` (PlayerScreen's NEXT_BEFORE_END, 25 s).
function csUpNextLeft(duration as dynamic, creditsAt as dynamic, left as float) as float
    if duration = invalid or creditsAt = invalid then return left
    if duration > 120 and creditsAt <= duration - 10 and duration - creditsAt <= 600 and creditsAt >= duration * 0.85 then return duration - creditsAt
    return left
end function

' Day 19: the credits answer's `start` (seconds), or invalid (none found, an older server's 404 body, not a number).
function csCreditsStart(data as dynamic) as dynamic
    if type(data) <> "roAssociativeArray" or data.start = invalid then return invalid
    t = type(data.start)
    if t = "roInteger" or t = "Integer" or t = "roFloat" or t = "Float" or t = "Double" or t = "roDouble" or t = "LongInteger" then return data.start * 1.0
    return invalid
end function

' Native credits (clearstream-nas/docs/NATIVE-CREDITS.md): does this credits answer settle the file? A start, or the
' server's verdict that it looked and found none: a `guess` key, even "guess": null (app/routers/media.py end_credits,
' the web player's own rule). {"start": null} (the file still downloading, its probe busy) and {"start": null,
' "duration": d} (a failed read of the file) are not: asked again.
function csCreditsTerminal(data as dynamic) as boolean
    if type(data) <> "roAssociativeArray" then return false
    if csCreditsStart(data) <> invalid then return true
    return data.DoesExist("guess")
end function

' Native credits: a viewing's asks for the credits (PlayerScreen askCredits): none yet.
function csCreditsAsks() as object
    return { done: false, asking: false, asks: 0, askedAt: invalid, path: "" }
end function

' Native credits: ask for the credits now, `left` seconds before the end, at `now` (whole seconds)? Never after a
' terminal answer (done) or with an ask on its way (asking; one older than 120 s is taken as lost: ApiTask gives up
' after 30 s); the first one in the last 660 s (day 19); each later one 60 s after the last one started (the web's
' rule), while more than 20 s are left, and at most 10 in all.
function csCreditsAskNow(c as object, left as float, now as integer) as boolean
    if c.done or c.asks >= 10 or left > 660 then return false
    if c.asks = 0 or c.askedAt = invalid then return true
    if c.asking and now - c.askedAt < 120 then return false
    return now - c.askedAt >= 60 and left > 20
end function

function csSavePoint(position as float, duration as float, at as integer) as object
    return { position: position, duration: duration, at: at }
end function

' Solid case 2 (12-28; the web's writeCheckpoint, clearstream-nas/docs/notes/playback/lost-places.md):
' a place that didn't change keeps the time it was really watched, so Back on a paused film never makes its old place
' look newer than one saved on another screen since. `last`: { id, position, duration, at } of the last point, or invalid.
function csPlaceAt(last as dynamic, id as dynamic, position as float, duration as float, now as integer) as integer
    if last <> invalid and last.id = id and last.position = position and last.duration = duration then return last.at
    return now
end function

' A newer point waits (replacing one still waiting). Returns the point to send now, or invalid: one is on its way,
' or a retry's wait runs; the waiting point goes then.
function csSaveOffer(line as object, point as object) as dynamic
    if line.waiting = invalid or point.at >= line.waiting.at then line.waiting = point
    return csSaveNext(line)
end function

function csSaveNext(line as object) as dynamic
    if line.flight <> invalid or line.retrying or line.waiting = invalid then return invalid
    line.flight = line.waiting
    line.waiting = invalid
    return line.flight
end function

' The server's answer for the point on its way: { send: the point to send now or invalid, retryIn: seconds before
' csSaveRetry, or 0 }. A point the server took, or refused for good (404: the file is gone; 422: not a point it
' takes; 401: signed out even after ApiTask signed in again, and sign-in takes over, csSignedOutBy), is done, and the
' waiting one goes at once. Anything else (unreachable, a timeout, busy, a 400 whose body a frozen server cut off)
' keeps it, unless a newer point waits, which then goes in its place after the wait.
function csSaveAnswered(line as object, ok as boolean, status as integer) as object
    sent = line.flight
    line.flight = invalid
    if sent = invalid then return { send: invalid, retryIn: 0 }
    if ok or status = 404 or status = 422 or status = 401 then
        if ok then line.saved = sent
        line.failures = 0
        return { send: csSaveNext(line), retryIn: 0 }
    end if
    if line.waiting = invalid then line.waiting = sent
    line.failures = line.failures + 1
    line.retrying = true
    return { send: invalid, retryIn: csSaveBackoff(line.failures) }
end function

' The retry's wait is over: the waiting point goes (the kept one, or a newer one).
function csSaveRetry(line as object) as dynamic
    line.retrying = false
    return csSaveNext(line)
end function

function csSaveBackoff(failures as integer) as integer
    wait = 2
    for i = 2 to failures
        wait = wait * 2
        if wait >= 30 then return 30
    end for
    return wait
end function

' When the point was seen, in the server's clock (`observed_at`), as Android stamps it: with the offset known (the
' server's clock minus this Roku's, csClockFromHeaders), the point's time plus it. Unknown: no stamp for a fresh point
' (seen within 60 s of `now`; the server stamps it as it runs it, and the line keeps this Roku's saves in order), this
' Roku's own clock for an older one (stamped "now" it would win over a newer point another screen saved since).
function csObservedAt(point as object, offset as dynamic, now as integer) as dynamic
    if offset <> invalid then
        stamp = point.at + offset
    else if now - point.at <= 60 then
        return invalid
    else
        stamp = point.at
    end if
    if stamp <= 0 then return invalid
    return stamp
end function

' The PUT /api/playback/{id} body for a point, stamped as it is sent.
function csSaveBody(point as object, offset as dynamic, now as integer) as object
    body = { position: point.position, duration: point.duration }
    stamp = csObservedAt(point, offset, now)
    if stamp <> invalid then body.observed_at = stamp
    return body
end function

' The server's clock minus this Roku's (whole seconds) from an answer's Date header ("Mon, 23 Nov 2026 07:05:00 GMT",
' RFC 9110), or invalid (no header, or one that doesn't read). `now`: this Roku's clock as the answer came. Every
' answer carries one, so the offset is known before the first save (the server's `server_time` comes only with
' GET /api/playback, which the player skips when the title page gave it the point). The integer seconds also keep
' clear of BrightScript's single-precision floats, which can't hold today's time to the second.
function csClockFromHeaders(headers as dynamic, now as integer) as dynamic
    if type(headers) <> "roArray" then return invalid
    date = ""
    for each header in headers
        for each name in header
            if LCase(name) = "date" then date = csText(header[name]).Trim()
        end for
    end for
    parts = date.Split(" ")
    if parts.Count() < 5 then return invalid
    months = { jan: "01", feb: "02", mar: "03", apr: "04", may: "05", jun: "06", jul: "07", aug: "08", sep: "09", oct: "10", nov: "11", dec: "12" }
    month = months[LCase(parts[2])]
    if month = invalid or Len(parts[4]) <> 8 or Len(parts[3]) <> 4 then return invalid
    dt = CreateObject("roDateTime")
    dt.FromISO8601String(parts[3] + "-" + month + "-" + Right("0" + parts[1], 2) + "T" + parts[4] + "Z")
    seconds = dt.AsSeconds()
    if seconds <= 0 then return invalid
    return seconds - now
end function

' Query for /api/media/{id}/hls: the full-timeline VOD session the server keeps for native players.
function csHlsQuery(start as float, audio as integer, hevc as boolean) as string
    q = "native_vod=true&start=" + Str(Int(start * 100) / 100).Trim() + "&audio=" + audio.ToStr()
    if hevc then q = q + "&hevc=true"
    return q
end function

function csUrlEncode(text as string) as string
    out = ""
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~"
    for i = 1 to Len(text)
        c = Mid(text, i, 1)
        if Instr(1, safe, c) > 0 then
            out = out + c
        else
            code = Asc(c)
            if code < 128 then
                out = out + "%" + Right("0" + UCase(StrI(code, 16)), 2)
            else
                ' UTF-8 encode via roByteArray
                ba = CreateObject("roByteArray")
                ba.FromAsciiString(c)
                for each b in ba
                    out = out + "%" + Right("0" + UCase(StrI(b, 16)), 2)
                end for
            end if
        end if
    end for
    return out
end function

function iif(condition as boolean, a as dynamic, b as dynamic) as dynamic
    if condition then return a
    return b
end function

' ---------- Day 22: Who's watching? (clearstream-nas/docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku")
' The TV web app's rules (core.js whoIdle, whoStillHere, whoTiles, initialOf, personName), in seconds. A Roku keeps
' Bearer tokens, not cookies, so the people who linked it are kept by the channel itself, in its registry (the
' device's own storage, never a web page's): [{name, token}] in link order, each a code sign-in's TV session
' (POST /api/auth/device/poll with token: true). The server's jar routes are for TVs that keep cookies; no server
' change. Choosing a person makes their token the channel's (GET /api/auth/session with it first, which is their use).

function csWhoIdleSeconds() as integer
    return 1800 ' the pick-up's own window: a pause or a snack keeps the person; a new sitting asks
end function

' `kept`: {user, at} (at: the TV's last use, epoch s) or invalid. A clock that went back more than a minute asks too.
function csWhoIdle(kept as dynamic, now as integer) as boolean
    if type(kept) <> "roAssociativeArray" or kept.user = invalid or kept.user = "" then return true
    at = 0
    if kept.at <> invalid then at = Int(kept.at)
    return now - at >= csWhoIdleSeconds() or at - now > 60
end function

function csWhoStillHere(kept as dynamic, user as dynamic, now as integer) as boolean
    if user = invalid or user = "" or type(kept) <> "roAssociativeArray" then return false
    return csText(kept.user) = csText(user) and not csWhoIdle(kept, now)
end function

' The tiles: the people who linked this Roku (link order), then the account signed in now when it isn't one of them
' (a password sign-in, which never joins: token ""). `token`: the channel's own token now (current). `focus`: the last
' person chosen here, else the one signed in now, else the first. {tiles: [{name, token, current}], focus}
function csWhoTiles(people as dynamic, signedIn as dynamic, token as dynamic, last as dynamic) as object
    tiles = []
    if type(people) = "roArray" then
        for each p in people
            if type(p) = "roAssociativeArray" and csText(p.name) <> "" and csText(p.token) <> "" then
                tiles.Push({ name: p.name, token: p.token, current: (csText(token) <> "" and p.token = token) })
            end if
        end for
    end if
    current = false
    named = -1
    for i = 0 to tiles.Count() - 1
        if tiles[i].current then current = true
        if tiles[i].name = csText(signedIn) then named = i
    end for
    if csText(signedIn) <> "" and not current and named < 0 then tiles.Push({ name: signedIn, token: "", current: true })
    focus = -1
    for i = 0 to tiles.Count() - 1
        if focus < 0 and csText(last) <> "" and tiles[i].name = last then focus = i
    end for
    if focus < 0 then
        for i = 0 to tiles.Count() - 1
            if focus < 0 and tiles[i].current then focus = i
        end for
    end if
    if focus < 0 then focus = 0
    return { tiles: tiles, focus: focus }
end function

' A new link (Add a person): it replaces an older link of the same account and goes last; over 8, the person who
' linked longest ago leaves. `dropped`: their tokens, whose TV sessions the channel signs out (nothing left unseen).
function csPeopleAdd(people as dynamic, name as string, token as string) as object
    kept = []
    dropped = []
    if type(people) = "roArray" then
        for each p in people
            if type(p) = "roAssociativeArray" and csText(p.token) <> "" then
                if csText(p.name) = name or p.token = token then
                    if p.token <> token then dropped.Push(p.token)
                else
                    kept.Push({ name: p.name, token: p.token })
                end if
            end if
        end for
    end if
    kept.Push({ name: name, token: token })
    while kept.Count() > 8
        dropped.Push(kept.Shift().token)
    end while
    return { people: kept, dropped: dropped }
end function

' A person whose TV session ended (Settings → Devices on their phone, a password reset, 90 days unused) or who signed
' out here: gone from the list.
function csPeopleDrop(people as dynamic, token as dynamic) as object
    out = []
    if type(people) <> "roArray" then return out
    for each p in people
        if type(p) = "roAssociativeArray" and csText(p.token) <> "" and p.token <> csText(token) then out.Push({ name: p.name, token: p.token })
    end for
    return out
end function

' Time to ask again: someone was chosen, the Roku had no key for 30 minutes, and the screen on top isn't the player
' (a film counts as use), Who's watching? itself, Add a person or the sign-in.
function csWhoDue(kept as dynamic, idleSeconds as integer, top as string) as boolean
    if type(kept) <> "roAssociativeArray" or csText(kept.user) = "" then return false
    if top = "PlayerScreen" or top = "WhosScreen" or top = "AddPersonScreen" or top = "SignInScreen" or top = "" then return false
    return idleSeconds >= csWhoIdleSeconds()
end function

' Day 22 review R1: how long the Roku has been unused: since the last key, or since the last use kept (a film playing
' counts every minute), whichever is sooner. Before, keys only: a 2-hour film watched hands-free asked Who's watching?
' 15 s after it ended. A clock that went back keeps the keys' figure.
function csWhoIdleFor(keySeconds as integer, kept as dynamic, now as integer) as integer
    if type(kept) <> "roAssociativeArray" or kept.at = invalid then return keySeconds
    since = now - Int(kept.at)
    if since < 0 or since >= keySeconds then return keySeconds
    return since
end function

' Day 22 review: a film playing is use, kept at most every 60 s (each save flushes the registry).
function csWhoPlaySave(kept as dynamic, now as integer) as boolean
    if type(kept) <> "roAssociativeArray" then return false
    return kept.at = invalid or now - Int(kept.at) >= 60 or now < Int(kept.at)
end function

' "Sbx member" for "sbx-member", "Quill" for "quill": only the words on the screen change, never the account.
function csPersonName(name as dynamic) as string
    out = CreateObject("roRegex", "[-_.\s]+", "").ReplaceAll(csText(name), " ").Trim()
    if out = "" then return ""
    return UCase(Left(out, 1)) + Mid(out, 2)
end function

function csInitialOf(name as dynamic) as string
    s = csText(name)
    for i = 1 to Len(s)
        c = Mid(s, i, 1)
        code = Asc(c)
        if (code >= 48 and code <= 57) or (code >= 65 and code <= 90) or (code >= 97 and code <= 122) or code >= 192 then return UCase(c)
    end for
    return "?"
end function

function csGoneWords(name as dynamic) as string
    return csPersonName(name) + " isn't on this TV any more."
end function

function csSignOutWords(name as dynamic) as string
    n = csPersonName(name)
    if n = "" then n = "you"
    return "Takes " + n + " off this TV"
end function

' The Video node's header for subtitle files: the person's Bearer token, else the password sign-in's cookie.
function csMediaAuthHeader(token as dynamic, cookie as dynamic) as string
    if csText(token) <> "" then return "Authorization: Bearer " + token
    return "Cookie: " + csText(cookie)
end function

' Day 40 (clearstream-nas/docs/TRICKPLAY.md): ask for scrub thumbnails for this playback-info? Not for a file still
' downloading (its frames aren't drawn) nor with thumbnails off.
function csTrickplayWanted(info as dynamic) as boolean
    if type(info) <> "roAssociativeArray" then return false
    if info.downloading <> invalid then return false
    t = type(info.trickplay)
    if (t = "Boolean" or t = "roBoolean") and not info.trickplay then return false
    return true
end function

' The BIF URL for the Video node's trickplay bar from a trickplay.json answer: a 200 with its index's `bif` path.
' "" for a 202 {status} (not drawn yet: no thumbnails this time), a 404 and anything else.
function csTrickplayBif(server as string, status as integer, data as dynamic) as string
    if status <> 200 or type(data) <> "roAssociativeArray" then return ""
    bif = csText(data.bif)
    if Left(bif, 1) <> "/" then return ""
    return csJoinUrl(server, bif)
end function

' One poll's answer: "ok" (the session, with its token), "denied" (the phone said no), "expired", "busy" (503 "disk":
' the approval waits for the next poll) or "wait" (428, 429, anything else: ask again).
function csDevicePollAct(status as integer, data as dynamic) as string
    if status = 200 and type(data) = "roAssociativeArray" and csIsTrue(data.authenticated) and csText(data.token) <> "" then return "ok"
    if status = 410 or status = 404 then return "expired"
    if status = 403 then return "denied"
    if status = 503 and type(data) = "roAssociativeArray" and csText(data.reason) = "disk" then return "busy"
    return "wait"
end function

' ---------- Day 22: playback-info's day-21 flags (clearstream-nas/docs/STREAMING.md "Day 21")
' `download_unknown`: the NAS couldn't ask its download client. Not known is not finished: an encoder stop is never the
' copy's damage then, as for a file still downloading.
function csMayBeDownloading(info as dynamic) as boolean
    if type(info) <> "roAssociativeArray" then return false
    return info.downloading <> invalid or csIsTrue(info.download_unknown)
end function

function csDownloadUnknown(info as dynamic) as boolean
    return type(info) = "roAssociativeArray" and csIsTrue(info.download_unknown)
end function

function csEncoderWordsFor(at as float, info as dynamic) as string
    if csDownloadUnknown(info) then return "Your NAS is slow to answer right now. Starting it again at " + csFormatTime(at) + "..."
    return csEncoderWords(at)
end function

' ---------- Day 23: play through a NAS drop (clearstream-nas/docs/STREAMING.md "Day 23: Roku plays through a NAS drop")
' A Video node in state "error" has stopped (Roku: only IgnoreStreamErrors keeps it going, by skipping the item), so its
' buffer is gone by then. What the channel controls is after: no give-up, the same session, words only where true.

' Where the node's film runs out, from its downloadedSegment field (SegStart s, SegDuration ms, Status 0 = arrived):
' the last arrived video or muxed segment's end, so a seek back moves it back too; `prev` for anything else.
function csSegmentEnd(seg as dynamic, prev as dynamic) as dynamic
    if type(seg) <> "roAssociativeArray" or seg.SegStart = invalid then return prev
    if seg.Status <> invalid and seg.Status <> 0 then return prev
    if seg.SegType <> invalid and (seg.SegType = 1 or seg.SegType = 3) then return prev ' audio, captions
    length = 0
    if type(seg.SegDuration) = "roString" or type(seg.SegDuration) = "String" then
        length = Val(seg.SegDuration) / 1000
    else if seg.SegDuration <> invalid then
        length = seg.SegDuration / 1000
    end if
    return seg.SegStart + length
end function

' Film the node held past `position` (seconds), or invalid when no segment was seen.
function csBufferAhead(bufferEnd as dynamic, position as float) as dynamic
    if bufferEnd = invalid then return invalid
    return bufferEnd - position
end function

' errorCode -1 (network: server down or unreachable) and -2 (connection timed out).
function csNetError(code as dynamic) as boolean
    if code = invalid then return false
    return code = -1 or code = -2
end function

' A /stats probe's answer: "alive" (the session is there), "none" (no answer: unreachable, a timeout, a 5xx from what
' stands in front of it) or "gone" (it answered without the session).
function csReach(ok as boolean, status as integer) as string
    if ok then return "alive"
    if status <= 0 or status >= 500 then return "none"
    return "gone"
end function

' After a Video error and its /stats probe. `ahead`: film held past the spot at the error (csBufferAhead); `drops`:
' probes unanswered so far in this outage; `tries`: reconnects since it last played. { act, words }:
' - "wait": the NAS doesn't answer. Probe again (PlayerScreen: every 2 s, never giving up; Back leaves). Silent on the
'   first miss when the node stopped holding more than 2 s of film, else the words: its film has run out.
' - "same": a network error and the session is there: the same session again at the spot, no new start, no words.
' - "old": anything else (the NAS answered without the session, a media error): the reconnect as before.
function csDropAct(net as boolean, reach as string, ahead as dynamic, drops as integer, tries as integer, at as float) as object
    if reach = "none" then
        if drops = 0 and ahead <> invalid and ahead > 2 then return { act: "wait", words: "" }
        return { act: "wait", words: csDropWords(at) }
    end if
    if reach = "alive" and net and tries = 0 then return { act: "same", words: "" }
    return { act: "old", words: "" }
end function

' Seconds before the next probe, so probes start 2 s apart (`took`: the last one's seconds; its own limit is 4 s).
function csDropWait(took as float) as float
    return csMax(0.2, 2 - took)
end function

' `held`: the drop has lasted csDropHeld's 10 minutes, so the film comes back paused (nobody may be watching by then).
function csDropWords(at as float, held = false as boolean) as string
    if held then return "Can't reach your NAS right now. Your film will be paused at " + csFormatTime(at) + " when it answers..."
    return "Can't reach your NAS right now. Going on from " + csFormatTime(at) + " when it answers..."
end function

' Day 23 review (S6): a NAS drop that began at `since` (seconds, invalid: none) has lasted 10 minutes by `now`. A NAS
' down all night otherwise resumed the film on its own hours later, to an empty room.
function csDropHeld(since as dynamic, now as integer) as boolean
    if since = invalid then return false
    return now - since >= 600
end function
