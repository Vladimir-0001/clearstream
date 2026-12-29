' Player flow: playback-info (+ subtitles, + saved position) -> /hls?native_vod=true -> Video node.
' The server's VOD playlist and fragment URLs carry their own playback_token, so the Video node needs no cookie
' for the stream; subtitle files are fetched with the session cookie via HttpHeaders.

sub init()
    m.SAVE_EVERY = 10 ' seconds between progress saves while playing
    m.NEXT_BEFORE_END = 25 ' offer the next episode this many seconds before the end
    m.NEXT_COUNTDOWN = 10
    m.MAX_RECOVERIES = 4
    m.MAX_LIMIT_WAITS = 10 ' day 12: the start limit's 429s in a row before the film's card (each waits <= 10 s)
    m.video = m.top.findNode("video")
    m.loading = m.top.findNode("loading")
    m.loadingArt = m.top.findNode("loadingArt")
    m.loadingTitle = m.top.findNode("loadingTitle")
    m.loadingSub = m.top.findNode("loadingSub")
    m.loadingStatus = m.top.findNode("loadingStatus")
    m.spinner = m.top.findNode("spinner")
    m.spinner.poster.uri = "pkg:/images/spinner.png"
    m.spinner.poster.width = 96
    m.spinner.poster.height = 96
    m.spinner.control = "start"
    m.tracks = m.top.findNode("tracks")
    m.trackList = m.top.findNode("trackList")
    m.trackList.observeField("itemSelected", "onTrackSelected")
    m.nextGroup = m.top.findNode("next")
    m.nextTitle = m.top.findNode("nextTitle")
    m.nextName = m.top.findNode("nextName")
    m.nextHint = m.top.findNode("nextHint")
    m.retryTimer = m.top.findNode("retryTimer")
    m.retryTimer.observeField("fire", "onRetry")
    m.errcheckTimer = m.top.findNode("errcheckTimer")
    m.errcheckTimer.observeField("fire", "onErrcheckTimeout")
    m.nextTimer = m.top.findNode("nextTimer")
    m.nextTimer.observeField("fire", "onNextTick")
    m.saveTimer = m.top.findNode("saveTimer")
    m.saveTimer.observeField("fire", "onSaveRetry")
    m.notice = m.top.findNode("notice")
    m.noticeText = m.top.findNode("noticeText")
    m.noticeTimer = m.top.findNode("noticeTimer")
    m.noticeTimer.observeField("fire", "onNoticeEnd")
    m.takenTimer = m.top.findNode("takenTimer") ' day 14: the screens card asks again while it shows
    m.takenTimer.observeField("fire", "onTakenAgain")
    m.dropTimer = m.top.findNode("dropTimer") ' day 23: the next NAS-drop probe (onReach)
    m.dropTimer.observeField("fire", "onDropProbe")
    ' Lost place (apps/roku/README.md "Lost place"): a failed ask for the saved point is asked again (savedTimer), then
    ' the card says so (lostPlace) instead of starting at 0:00 and saving that over the place.
    m.savedTimer = m.top.findNode("savedTimer")
    m.savedTimer.observeField("fire", "onSavedAgain")
    m.lostPlace = m.top.findNode("lostPlace")
    m.lostList = m.top.findNode("lostList")
    m.lostName = m.top.findNode("lostName") ' the film, as the loading view named it (which the card covers)
    words = csLostPlaceWords()
    m.top.findNode("lostTitle").text = words.title
    m.top.findNode("lostText").text = words.text
    choices = CreateObject("roSGNode", "ContentNode")
    for each choice in words.choices
        item = choices.createChild("ContentNode")
        item.title = choice
    end for
    m.lostList.content = choices
    m.lostList.observeField("itemSelected", "onLostChoice")
    m.savedTries = 0 ' failed asks for the saved point in a row
    m.lostShown = false
    m.keepSaved = false ' Play from the start on the card: this viewing never saves a point
    m.nasFailed = false ' fail() showed the NAS's error: the lost-place card stays away (round 1, #835)
    m.SAVED_WITHIN = 6000 ' ms each ask for the saved point waits (csRequestWithin), not csHttp's 30 s
    m.DROP_PROBE_MS = 4000 ' a probe's own limit (csRequestWithin); errcheckTimer (5 s) is the backstop
    m.probeClock = CreateObject("roTimespan")
    m.drops = 0 ' probes unanswered in this outage
    m.dropSince = invalid ' nowSec() when this outage began (csDropHeld)
    m.reaching = false ' a /healthz probe is out: no session to ask about, so no new start until the NAS answers
    m.bufferEnd = invalid ' where the node's film runs out (csSegmentEnd)
    m.errorAhead = invalid
    m.errorNet = false
    m.attached = invalid ' the session the node plays, for the same session again (csDropAct "same")
    m.BEAT_EVERY = 10000 ' ms between playing heartbeats (day 3)
    m.beatClock = CreateObject("roTimespan")
    m.beating = false
    m.replaced = ""
    m.encoderStop = invalid ' where its encoder last stopped (day 6), in film time
    m.damagedAt = invalid ' the damage card's spot while it shows
    m.sound = "" ' "other"/"silent": the conversion couldn't read the sound (day 6)
    m.soundNoted = ""
    m.viewerPaused = false ' the viewer paused this viewing, kept through every new session (day 7, csPauseFlag)
    m.holding = false ' this session pauses itself on its first "playing" (csSessionStart "hold")
    m.choseToPlay = false ' Skip ahead: the next session plays
    m.pausedNote = false ' "Ready. Paused at ..." is in the notice
    m.startSeq = 0 ' counts session starts: an answer about an older one changes nothing (day 8)
    m.takenText = "" ' the screen limit's card shows, in the server's words (day 8, csAsksTaken)
    m.taking = false ' its take-back is on its way
    m.takenSaid = "" ' why the card's last press didn't work, kept when the card asks again (day 14)
    m.nextSaid = false ' /display said `next` (an episode or null): no guess of our own (day 9, csNextSaid)
    m.audioWant = invalid ' the soundtrack chosen in this run of episodes, carried by Next (day 9 follow-up, csAudioWant)
    m.audioNote = "" ' "This episode has no Spanish soundtrack...", said once it plays
    m.startAfterInfo = invalid ' a session start waiting for playback-info's tracks (startSession)
    m.video.notificationInterval = 1
    m.video.observeField("state", "onVideoState")
    m.video.observeField("position", "onPosition")
    m.video.observeField("downloadedSegment", "onSegment")
    m.clock = CreateObject("roTimespan")
    m.audio = 0
    m.subtitle = ""
    m.subtitles = []
    m.lastSaved = -1000 ' the last point the server took (day 11: not the last one sent)
    m.lastOffered = -1000 ' the last point put in the save line: one every SAVE_EVERY s of film while playing
    m.saveLine = csSaveLine() ' day 11: one save on its way, the newest waiting, kept until the server takes it
    m.clockOffset = invalid ' day 11: the server's clock minus this Roku's (csClockFromHeaders), for observed_at
    m.position = 0
    m.recoveries = 0
    m.limitWaits = 0 ' day 12: 429s in a row (onSession)
    m.retrySpot = invalid
    m.started = false
    m.bif = "" ' day 40: the trickplay bar's thumbnails (askTrickplay), once asked per opening
    m.bifAsked = false
    m.credits = invalid ' native credits: this viewing's asks for the credits (askCredits, csCreditsAsks)
    m.closing = false
    m.nextDismissed = false
    m.metrics = {}
end sub

sub onParams()
    p = m.top.params
    m.p = p
    ' A full episode counts unless resumed or interrupted by a remote key.
    m.unattended = 1
    if p.unattended <> invalid then m.unattended = m.unattended + p.unattended
    m.confirmNext = false
    m.mediaId = p.mediaId
    m.audioWant = p.audioWant
    m.clock.Mark()
    m.loadingTitle.text = csText(p.title)
    m.loadingSub.text = csText(p.subtitle)
    m.loadingStatus.text = "Preparing your stream..."
    id = m.mediaId.ToStr()
    hevc = ""
    if m.global.hevc then hevc = "?hevc=true"
    ' Press-to-picture: the session request runs alongside playback-info and the subtitle list; the stream
    ' is attached once all three are in (subtitle tracks must be on the content before it plays).
    m.waiting = 2
    csRequest("info", "GET", "/api/media/" + id + "/playback-info" + hevc, invalid)
    csRequest("subs", "GET", "/api/media/" + id + "/subtitles", invalid)
    if p.position = invalid or p.position < 0 then
        askSavedPlace()
    else
        m.position = p.position
        if m.position > 0 then m.unattended = 0
        startSession(m.position)
    end if
    m.ready = p.ready
    ' Day 8: the server names the show's next episode on the NAS (csNextFromDisplay); it wins over the episode list.
    if csText(p.kind) <> "movie" then csRequest("display", "GET", "/api/media/" + id + "/display", invalid)
    if p.kind = "series" and csText(p.titleId) <> "" and p.season <> invalid and type(m.ready) <> "roArray" then
        csRequest("episodes", "GET", "/api/library/series/" + p.titleId + "/episodes", invalid)
    end if
end sub

function teardown(_params as object) as object
    m.closing = true
    m.nextTimer.control = "stop"
    m.retryTimer.control = "stop"
    m.errcheckTimer.control = "stop"
    m.noticeTimer.control = "stop"
    m.saveTimer.control = "stop"
    m.takenTimer.control = "stop"
    m.dropTimer.control = "stop"
    m.savedTimer.control = "stop" ' lost place: no ask after the player has gone
    saveProgress(true)
    m.video.control = "stop"
    stopSession()
    ' Keep the save and stop requests running; drop everything else.
    if m.tasks <> invalid then
        for each id in m.tasks
            if Left(id, 4) <> "save" and Left(id, 4) <> "stop" and id <> "damage" then
                m.tasks[id].unobserveField("response")
                m.tasks[id].control = "STOP"
            end if
        end for
    end if
    return {}
end function

function resumed(_params as object) as object
    return {}
end function

sub onApiResponse(event as object)
    r = csTakeResponse(event)
    clock = csClockFromHeaders(r.headers, nowSec()) ' day 11: every answer says the server's time
    if clock <> invalid then m.clockOffset = clock
    if r.id = "save" then
        onSaved(r)
        return
    end if
    if m.closing then return
    ' A 401 has gone to sign-in (csTakeResponse), except the take-back's, which kept this sign-in (day 9): its card says it.
    if r.status = 401 and r.id <> "takeback" then return
    if r.id = "info" then
        if not r.ok then
            fail(r.error)
            return
        end if
        m.info = r.data
        if m.info.mode = "unreadable" then
            fail(csText(m.info.reason))
            return
        end if
        if m.duration = invalid then m.duration = m.info.duration
        ' Day 9 follow-up (U9-4): the language chosen in the last episode when this one has it, else the first track as
        ' before, saying so once it plays. Its session waited for this answer (startSession).
        if m.audioWant <> invalid then
            picked = csPickAudio(m.info.audio, m.audioWant)
            if picked >= 0 then
                m.audio = picked
            else
                m.audioNote = csAudioMissing(m.info.audio, m.audioWant, m.audio)
            end if
        end if
        m.waiting = m.waiting - 1
        if m.startAfterInfo <> invalid then
            at = m.startAfterInfo
            m.startAfterInfo = invalid
            startSession(at)
        end if
        maybeAttach()
    else if r.id = "subs" then
        if r.ok and type(r.data) = "roArray" then m.subtitles = csOfferedSubtitles(r.data)
        m.waiting = m.waiting - 1
        maybeAttach()
    else if r.id = "saved" then
        onSavedPlace(r)
    else if r.id = "episodes" then
        if r.ok then m.ready = csReadyEpisodes(r.data.episodes, invalid)
        return
    else if r.id = "display" then
        if r.ok then m.serverNext = csNextFromStatus(r.data, m.mediaId) ' day 16: `next_status` first (an episode on its way)
        m.nextSaid = r.ok and csNextSaid(r.data) ' day 9: `next: null` hides the episode list's guess
        return
    else if r.id = "credits" then
        onCredits(r) ' day 19 (askCredits); native credits: asked again until a terminal answer
        return
    else if r.id = "trickplay" then
        onTrickplay(r)
    else if r.id = "session" then
        onSession(r)
    else if r.id = "taken" then
        if m.askedSeq <> m.startSeq then return ' a start since: nothing opens
        text = ""
        if r.ok then text = csTakenClock(r.data, localNowSec(), clock24()) ' day 12: "since 03:10", never "1 s ago"
        if text = "" then
            fail(m.refused) ' an older server, or none recorded: the 409's own words, as before
        else
            showTaken(text, "")
        end if
    else if r.id = "takenAgain" then
        onTakenAgainAnswer(r)
    else if r.id = "takeback" then
        if m.takenText = "" or m.askedSeq <> m.startSeq then return
        m.taking = false
        said = csTakeBackFailed(r.status, r.ok, r.error)
        if said <> "" then
            showTaken(m.takenText, said)
            return
        end if
        m.takenText = ""
        m.recoveries = 0
        m.choseToPlay = true ' "Play here": it plays, even after a pause
        m.loadingStatus.text = ""
        startSession(m.sessionStart)
    else if r.id = "beat" then
        m.beating = false
        if not askedAbout(m.beatSession) then return ' an answer about a session this Roku has left
        if csStoppedBy(r.status, r.headers) <> "" then
            restartStopped()
        else if r.ok and type(r.data) = "roAssociativeArray" and csSoundNote(r.data.audio) <> "" then
            ' Native VOD says what sound its conversion plays only here (day 6): its playlist is static. An encoder's
            ' stop (X-Clearstream-Ended) is left to the Video node, which meets it where it runs out.
            m.sound = csText(r.data.audio)
            soundDue()
        end if
    else if r.id = "reach" then
        onNasProbe(r.ok)
    else if r.id = "errcheck" then
        if not askedAbout(m.checkSession) then return ' answered late, after onErrcheckTimeout, or about a left session
        m.checkSession = invalid
        m.errcheckTimer.control = "stop"
        if csStoppedBy(r.status, r.headers) <> "" then
            restartStopped()
        else if csEndedBy(r.status, r.headers) = "encoder" then
            encoderEnded() ' day 6: not a reconnect
        else
            onReach(csReach(r.ok, r.status)) ' day 23
        end if
    end if
end sub

' ---------- lost place ----------

' Lost place (apps/roku/README.md "Lost place", the web's and the TV app's rule since 2026-12-22): Search and a deep
' link open with no point of their own and ask for the saved one. A failed ask started the film at 0:00, and the
' saves from then on wrote over the real place. Now a failed ask is asked again twice (csSavedRetryWait), then the card
' says so, and nothing plays or saves until the viewer chooses.
sub onSavedPlace(r as object)
    if m.nasFailed then return ' round 1 (#835): the NAS's error is up (fail); the place no longer matters
    if csSavedKnown(r) then
        m.savedTries = 0
        m.position = csResumePoint(r.data.position, r.data.duration)
        if m.position > 0 then m.unattended = 0
        startSession(m.position)
        return
    end if
    wait = csSavedRetryWait(m.savedTries, r.headers)
    if wait < 0 then
        showLostPlace()
        return
    end if
    m.savedTries = m.savedTries + 1
    m.savedTimer.duration = wait
    m.savedTimer.control = "start"
end sub

sub onSavedAgain()
    if m.closing or m.lostShown or m.nasFailed then return
    askSavedPlace()
end sub

' Round 1 (#835): each ask gives up after SAVED_WITHIN ms (status 0, asked again as any failure), not csHttp's 30 s,
' so a NAS that hangs shows the card in ~20 s instead of ~91 s of spinner.
sub askSavedPlace()
    csRequestWithin("saved", "/api/playback/" + m.mediaId.ToStr(), m.SAVED_WITHIN)
end sub

sub showLostPlace()
    if m.nasFailed then return
    m.savedTries = 0
    m.lostName.text = csText(m.p.title)
    m.lostShown = true
    m.loading.visible = false
    m.lostPlace.visible = true
    m.lostList.jumpToItem = 0 ' Play from the start, focused
    m.lostList.setFocus(true)
end sub

sub hideLostPlace()
    m.lostShown = false
    m.lostPlace.visible = false
    m.loading.visible = true
    m.spinner.visible = true
    m.spinner.control = "start"
end sub

sub onLostChoice()
    lostChoose(m.lostList.itemSelected)
end sub

' 0 Play from the start, 1 Try again, 2 Close (csLostPlaceWords' choices).
sub lostChoose(choice as integer)
    if not m.lostShown or m.closing or m.nasFailed then return
    if choice = 2 then
        csNavigate({ type: "back" })
        return
    end if
    hideLostPlace()
    if choice = 0 then
        m.keepSaved = true
        m.position = 0
        startSession(0)
    else
        askSavedPlace()
    end if
end sub

' ---------- session ----------

sub startSession(start as float)
    ' Day 13: a start of its own spends any pending retry (a 429's wait, a 503's or a recovery's back-off). Left
    ' running, the timer fired later and onRetry started a second session for the same viewing.
    m.retryTimer.control = "stop"
    m.dropTimer.control = "stop" ' day 23: and a NAS-drop probe's
    m.reaching = false
    ' Day 9 follow-up: a carried soundtrack needs playback-info's track list to choose its track (onApiResponse "info").
    if m.audioWant <> invalid and m.info = invalid then
        m.startAfterInfo = start
        m.loading.visible = true
        return
    end if
    m.startSeq = m.startSeq + 1
    m.takenText = "" ' a start: the screen limit's card no longer applies
    m.takenTimer.control = "stop"
    ' Day 12 review: a start asks its own spot, so an earlier 429's spot (onSession) is spent. Kept, a later 503's
    ' retry (onRetry) went back to that old spot instead of m.position.
    m.retrySpot = invalid
    m.sessionStart = start
    m.loading.visible = true
    q = csHlsQuery(start, m.audio, m.global.hevc = true)
    csRequest("session", "GET", "/api/media/" + m.mediaId.ToStr() + "/hls?" + q, invalid)
end sub

sub onSession(r as object)
    ' Starting again after its encoder stopped, and the server can't convert that spot at all (422): the copy.
    ' Day 22: not while the NAS couldn't ask its download client (download_unknown): not known is not damaged.
    if not r.ok and r.status = 422 and m.encoderStop <> invalid and not csDownloadUnknown(m.info) then
        if Abs(m.sessionStart - m.encoderStop) < 30 then
            damaged(m.encoderStop, true)
            return
        end if
    end if
    if not r.ok then
        ' Day 12: the NAS's start limit (csLimitWait): wait Retry-After and ask again at the spot this start asked for,
        ' saying so. Not a recovery (the NAS said when); bounded by MAX_LIMIT_WAITS in a row all the same.
        wait = csLimitWait(r.status, r.headers)
        if wait > 0 and m.limitWaits < m.MAX_LIMIT_WAITS then
            m.limitWaits = m.limitWaits + 1
            m.loadingStatus.text = csSlowDownWords()
            m.retrySpot = m.sessionStart
            m.retryTimer.duration = wait
            m.retryTimer.control = "start"
            return
        end if
        if r.status = 0 and m.started then
            ' Day 23: a reconnect the NAS doesn't answer. Before, the 4th made it "Can't reach the server" for good, so
            ' a drop of ~20 s ended the film. Now the drop's words at the same spot, with no limit; Back leaves.
            ' Review S6: the next start only once the NAS answers a 4 s /healthz probe (onNasProbe). Started again every
            ' ~32 s, a NAS that stalls could make a session for each start it answered after Roku gave up on it.
            dropBegun()
            m.loadingStatus.text = dropWords(m.sessionStart)
            m.retrySpot = m.sessionStart
            m.dropTimer.duration = 2
            m.dropTimer.control = "start"
            return
        end if
        if (r.status = 503 or r.status = 0) and m.recoveries < m.MAX_RECOVERIES then
            ' Busy encoder or a dropped link: try again shortly.
            m.recoveries = m.recoveries + 1
            m.loadingStatus.text = r.error
            m.retryTimer.duration = 2 * m.recoveries
            m.retryTimer.control = "start"
            return
        end if
        if csAsksTaken(r.status, csText(r.error)) then
            ' Day 8: which screen took this one's place, then the card. Its words show meanwhile.
            m.refused = r.error
            m.askedSeq = m.startSeq
            m.spinner.control = "stop"
            m.spinner.visible = false
            m.loadingStatus.text = r.error
            csRequest("taken", "GET", "/api/media/screens/taken", invalid)
            return
        end if
        fail(r.error)
        return
    end if
    m.limitWaits = 0 ' day 12
    dropOver() ' review S6: before attach, which holds a viewer's pause
    m.metrics.sessionMs = m.clock.TotalMilliseconds()
    oldSession = m.session
    m.session = r.data.session
    if oldSession <> invalid and oldSession <> m.session then stopSessionId(oldSession)
    m.replaced = csText(r.data.replaced) ' this start stopped another screen: said once it plays (day 3)
    if csSoundNote(r.data.audio) <> "" then m.sound = csText(r.data.audio) ' said once it plays (day 6)
    m.beatClock.Mark()
    if r.data.duration <> invalid then m.duration = r.data.duration
    m.pendingSession = r.data
    maybeAttach()
end sub

sub maybeAttach()
    if m.waiting > 0 or m.pendingSession = invalid or m.closing then return
    attach(m.pendingSession)
    m.pendingSession = invalid
end sub

sub attach(session as object)
    m.attached = session
    m.bufferEnd = invalid ' day 23: new content, nothing held yet
    server = m.global.server
    content = CreateObject("roSGNode", "ContentNode")
    content.url = csJoinUrl(server, session.playlist)
    content.streamFormat = "hls"
    content.title = csText(m.p.title)
    content.secondaryTitle = csText(m.p.subtitle)
    content.playStart = m.sessionStart
    content.httpHeaders = [csMediaAuthHeader(m.global.token, m.global.cookie)] ' day 22: the chosen person's token
    if m.bif <> "" then setBif(content) ' day 40: a new session of this opening keeps its thumbnails
    if m.duration <> invalid then content.length = Int(m.duration)
    tracks = []
    for each s in m.subtitles
        tracks.Push({
            Language: csText(s.language), Description: csText(s.label),
            TrackName: server + "/api/media/" + m.mediaId.ToStr() + "/subtitles/" + s.id + ".vtt"
        })
    end for
    if tracks.Count() > 0 then content.subtitleTracks = tracks
    m.video.content = content
    if m.subtitle <> "" then
        m.video.subtitleTrack = m.subtitle
        m.video.globalCaptionMode = "On"
    end if
    ' Day 7 (U6-1 on Roku): a viewer's pause survives a new session. The node starts it ("play") and pauses on its
    ' first "playing" (onVideoState), muted until then. Not "prebuffer": what the node shows and which keys work
    ' after a prebuffer with no play can't be checked without a Roku; play-then-pause is the ordinary path, and if
    ' the pause didn't take, the film plays, as before, rather than sitting stuck.
    m.holding = csSessionStart(m.viewerPaused, m.choseToPlay) = "hold"
    m.choseToPlay = false
    if m.holding then m.video.mute = true
    m.video.control = "play"
    m.video.setFocus(true)
    m.metrics.contentSetMs = m.clock.TotalMilliseconds()
    m.top.metrics = m.metrics
    print "CS_METRIC session_ready_ms="; m.metrics.sessionMs; " content_set_ms="; m.metrics.contentSetMs
end sub

sub onRetry()
    if m.closing then return
    if m.retrySpot <> invalid then ' day 12: a 429's wait asks again where that start asked
        at = m.retrySpot
        m.retrySpot = invalid
        startSession(at)
        return
    end if
    startSession(m.position)
end sub

sub stopSession()
    if m.session <> invalid then stopSessionId(m.session)
    m.session = invalid
end sub

sub stopSessionId(id as string)
    csRequest("stop" + id, "DELETE", "/api/media/hls/" + id, invalid)
end sub

' ---------- playback ----------

sub onVideoState()
    state = m.video.state
    m.viewerPaused = csPauseFlag(m.viewerPaused, state, m.holding)
    m.holding = csStillHolding(m.holding, state) ' a pause while it buffered ends the hold (day-7 review)
    if state = "playing" then
        m.loading.visible = false
        m.spinner.control = "stop"
        if not m.started then
            m.started = true
            m.metrics.pressToPictureMs = m.clock.TotalMilliseconds()
            m.top.metrics = m.metrics
            print "CS_METRIC press_to_picture_ms="; m.metrics.pressToPictureMs
            reportStart()
            askTrickplay() ' day 40: after the picture, never in front of it
        end if
        m.recoveries = 0
        m.drops = 0
        m.dropSince = invalid
        if m.holding then
            ' A new session of a film the viewer paused: pause it again, and say so. The other notes wait for Play.
            m.holding = false
            m.video.control = "pause"
            at = m.video.position
            if at <= 0 then at = m.sessionStart
            m.noticeTimer.control = "stop"
            m.noticeText.text = csPausedWords(at)
            m.notice.visible = true
            m.pausedNote = true
            return
        end if
        m.video.mute = false
        if m.pausedNote then
            m.pausedNote = false
            m.notice.visible = false
        end if
        if m.replaced <> "" then
            m.noticeText.text = m.replaced
            m.replaced = ""
            m.notice.visible = true
            m.noticeTimer.duration = 12
            m.noticeTimer.control = "start"
        end if
        soundDue()
    else if state = "paused" then
        m.video.mute = false
        saveProgress(true)
    else if state = "finished" then
        finished()
    else if state = "error" then
        onVideoError()
    end if
end sub

' A deploy or the idle reaper ends the session (404s); the encoder may also have died. Reconnect at the same
' point a few times before saying so. The Video node shows no response headers, so first ask the session's /stats
' whether another screen took it (day 3): that is a fresh start, not a reconnect.
' Day 23: the probe is also how a NAS drop is told apart (onReach): it no longer reconnects at once.
sub onVideoError()
    if m.closing then return
    msg = csText(m.video.errorMsg)
    m.errorNet = csNetError(m.video.errorCode)
    m.errorAhead = csBufferAhead(m.bufferEnd, m.position)
    ' ahead: what the node held when it stopped (a device answers whether Roku stops before its buffer ends).
    print "CS_VIDEO_ERROR code="; m.video.errorCode; " msg="; msg; " at="; m.position; " ahead="; m.errorAhead
    if m.session = invalid then
        recoverFromError(msg)
        return
    end if
    m.errorMsg = msg
    m.drops = 0
    m.loading.visible = true
    m.spinner.control = "start"
    m.loadingStatus.text = ""
    probe()
end sub

sub probe()
    m.checkSession = m.session
    m.probeClock.Mark()
    csRequestWithin("errcheck", "/api/media/hls/" + m.session + "/stats", m.DROP_PROBE_MS)
    m.errcheckTimer.control = "start"
end sub

' Day-4 review: the /stats check got no answer by errcheckTimer (a dropped link): day 23, that is a NAS that doesn't
' answer (onReach "none"), instead of a spinner with no end.
sub onErrcheckTimeout()
    if m.closing then return
    if m.reaching then
        onNasProbe(false)
        return
    end if
    if not askedAbout(m.checkSession) then return
    m.checkSession = invalid
    onReach("none")
end sub

' Day 23 (clearstream-nas/docs/STREAMING.md "Day 23: Roku plays through a NAS drop"; csDropAct). Before, every probe
' that didn't answer was "Reconnecting...", the session's DELETE and a new start, and the 4th ended the film.
sub onReach(reach as string)
    if m.closing then return
    d = csDropAct(m.errorNet, reach, m.errorAhead, m.drops, m.recoveries, m.position)
    if d.act = "wait" then
        dropBegun()
        m.drops = m.drops + 1
        if d.words <> "" then m.loadingStatus.text = dropWords(m.position)
        m.dropTimer.duration = csDropWait(m.probeClock.TotalMilliseconds() / 1000)
        m.dropTimer.control = "start"
        return
    end if
    m.drops = 0
    if d.act = "same" and m.attached <> invalid then
        ' The NAS has its session still: the same one again, from the frame it reached.
        dropOver()
        m.recoveries = m.recoveries + 1
        m.loadingStatus.text = ""
        m.sessionStart = m.position
        attach(m.attached)
        return
    end if
    recoverFromError(m.errorMsg)
end sub

sub onDropProbe()
    if m.closing then return
    if m.session = invalid or m.retrySpot <> invalid then
        probeNas() ' no session to ask about, or a start the NAS didn't answer (onSession)
        return
    end if
    probe()
end sub

' Review S6: is the NAS there before a new start is asked? /healthz (no database, no account) within 4 s.
sub probeNas()
    m.reaching = true
    m.probeClock.Mark()
    csRequestWithin("reach", "/healthz", m.DROP_PROBE_MS)
    m.errcheckTimer.control = "start"
end sub

sub onNasProbe(ok as boolean)
    if not m.reaching then return
    m.reaching = false
    m.errcheckTimer.control = "stop"
    if ok then
        at = m.position
        if m.retrySpot <> invalid then at = m.retrySpot
        startSession(at)
        return
    end if
    at = m.position
    if m.retrySpot <> invalid then at = m.retrySpot
    m.loadingStatus.text = dropWords(at)
    m.dropTimer.duration = csDropWait(m.probeClock.TotalMilliseconds() / 1000)
    m.dropTimer.control = "start"
end sub

sub dropBegun()
    if m.dropSince = invalid then m.dropSince = nowSec()
end sub

function dropWords(at as float) as string
    return csDropWords(at, csDropHeld(m.dropSince, nowSec()))
end function

' The drop is over: one of 10 minutes or more comes back paused, as a viewer's own pause does (csSessionStart "hold").
sub dropOver()
    if csDropHeld(m.dropSince, nowSec()) then m.viewerPaused = true
    m.dropSince = invalid
end sub

' Day 23: the last arrived segment's end (csSegmentEnd); a failed one changes nothing and says nothing.
sub onSegment()
    m.bufferEnd = csSegmentEnd(m.video.downloadedSegment, m.bufferEnd)
end sub

sub recoverFromError(msg as string)
    if m.closing then return
    if m.recoveries < m.MAX_RECOVERIES then
        m.recoveries = m.recoveries + 1
        m.loading.visible = true
        m.spinner.control = "start"
        m.loadingStatus.text = "Reconnecting..."
        stopSession()
        m.retryTimer.duration = 1 + m.recoveries
        m.retryTimer.control = "start"
        return
    end if
    fail("The stream stopped and couldn't restart. " + msg)
end sub

sub onPosition()
    p = m.video.position
    if p > 0 then m.position = p
    ' Played on well past where its encoder stopped (day 6): a later stop is a new spot.
    if m.encoderStop <> invalid and m.video.state = "playing" and m.position > m.encoderStop + 30 then m.encoderStop = invalid
    saveProgress(false)
    checkNext()
    beat()
end sub

' The playing heartbeat (day 3): every 10 s while the picture moves (not paused or buffering), so the server counts
' this Roku as watching while it plays from its buffer, and hears within seconds when another screen took the
' session. An old server ignores playing=1 and sends no X-Clearstream-Stopped: nothing changes there.
sub beat()
    if m.session = invalid or m.beating or m.video.state <> "playing" then return
    if m.beatClock.TotalMilliseconds() < m.BEAT_EVERY then return
    m.beatClock.Mark()
    m.beating = true
    m.beatSession = m.session
    csRequest("beat", "GET", csBeatPath(m.session), invalid)
end sub

' The session a request asked about is still this screen's.
function askedAbout(session as dynamic) as boolean
    if m.session = invalid or session = invalid then return false
    return session = m.session
end function

' Another screen took this session's place (PT-3, day 3: X-Clearstream-Stopped on its 404). Not a network problem,
' so no "Reconnecting..." and no retries: start again at once, and the start's answer is what shows: the server's
' reason (409: "Your account is already playing on 2 other screens... Playback here stopped when one of them
' started...") or the film again when the account has room by then.
sub restartStopped()
    if m.closing then return
    print "CS_SESSION_STOPPED session="; m.session
    m.session = invalid ' already gone on the server: no DELETE for it
    m.video.control = "stop"
    m.notice.visible = false
    m.loading.visible = true
    m.spinner.visible = true
    m.spinner.control = "start"
    m.loadingStatus.text = ""
    startSession(m.position)
end sub

sub onNoticeEnd()
    m.notice.visible = false
    soundDue() ' a sound note waits for another screen's note
end sub

' The conversion couldn't read the sound (day 6: the /hls answer's or /stats' `audio`): said for 10 s once it plays,
' once a viewing for each.
sub soundDue()
    audioDue()
    if m.sound = "" or m.sound = m.soundNoted or not m.started or m.video.state <> "playing" or m.notice.visible then return
    text = csSoundNote(m.sound)
    if text = "" then return
    m.soundNoted = m.sound
    m.noticeText.text = text
    m.notice.visible = true
    m.noticeTimer.duration = 10
    m.noticeTimer.control = "start"
end sub

' Day 9 follow-up (U9-4): the next episode has no track in the chosen language (csAudioMissing): said for 10 s once
' it plays.
sub audioDue()
    if m.audioNote = "" or not m.started or m.video.state <> "playing" or m.notice.visible then return
    m.noticeText.text = m.audioNote
    m.audioNote = ""
    m.notice.visible = true
    m.noticeTimer.duration = 10
    m.noticeTimer.control = "start"
end sub

' Its encoder stopped after writing part of the film (day 6; docs/PLAY-NOW.md "Day 6"). The Video node played what it
' held and reported an error; /stats said X-Clearstream-Ended. As the web player: start again once, there, saying so,
' never "Reconnecting...". A second stop within 30 s of film of the first is the copy (damaged). A file still
' downloading only starts again (its encoder waits on pieces). In the film's last seconds it ends there.
sub encoderEnded()
    if m.closing then return
    at = m.position
    last = m.encoderStop
    if csMayBeDownloading(m.info) then last = invalid ' day 22: or the NAS couldn't say (download_unknown)
    act = csEncoderAct(at, last, m.duration)
    print "CS_ENCODER_ENDED session="; m.session; " at="; at; " act="; act
    if act = "none" then
        finished()
        return
    else if act = "damaged" then
        damaged(at)
        return
    end if
    m.encoderStop = at
    m.video.control = "stop"
    m.notice.visible = false
    m.loading.visible = true
    m.spinner.visible = true
    m.spinner.control = "start"
    m.loadingStatus.text = csEncoderWordsFor(at, m.info)
    stopSession() ' the server still lists it: its DELETE frees the place
    startSession(at)
end sub

' Twice near one spot, or `refused` (one stop and a start again there the NAS can't convert; day-6 review 4): the copy is
' damaged there. The film stops with the words and a way past it (OK), or Back.
sub damaged(spot as float, refused = false as boolean)
    print "CS_ENCODER_DAMAGED at="; spot
    m.encoderStop = invalid
    m.retryTimer.control = "stop"
    m.video.control = "stop"
    stopSession()
    m.damagedAt = spot
    reportDamaged(spot, refused)
    m.loading.visible = true
    m.spinner.control = "stop"
    m.spinner.visible = false
    hint = "  Press Back to return."
    if canSkipDamage() then hint = "  OK: skip ahead 1 minute · Back: return"
    m.loadingStatus.text = csDamagedWords(spot, refused) + hint
    m.loading.setFocus(true)
end sub

' Day 8: the screen limit's card (csAsksTaken): the server's words for which screen took this one's place, with
' OK for "Play here instead" and Back to return. `said`: why the last press didn't work.
sub showTaken(text as string, said as string)
    m.takenText = text
    m.takenSaid = said
    m.taking = false
    m.takenTimer.control = "start" ' day 14: asks again in 12 s while it shows (onTakenAgain)
    m.loading.visible = true
    m.spinner.control = "stop"
    m.spinner.visible = false
    m.loadingStatus.text = csTakenWords(text, said)
    m.loading.setFocus(true)
end sub

' One press, one ask (m.taking). The start follows only while the card still shows for the same start (Back tears the
' screen down and stops this task: nothing reopens).
sub takeBack()
    if m.taking then return
    m.taking = true
    m.takenTimer.control = "stop" ' its answer shows the card again (showTaken) or starts
    m.askedSeq = m.startSeq
    m.spinner.visible = true
    m.spinner.control = "start"
    m.loadingStatus.text = ""
    ' Day 9: with this sign-in only. A 401 signed in again (ApiTask) and asked as a new sign-in, which the server has no
    ' place for: 409, and the start went ahead into the plain limit. Now the card says the sign-in has ended.
    csRequestOnce("takeback", "POST", "/api/media/screens/take-back", invalid)
end sub

' Day 14 (docs/PLAY-NOW.md "Day 14: apps" item 3; the web's, the TV app's and Android's card since day 12-13): the
' card showed the NAS's answer from when it came up, so a screen that went quiet or stopped while it showed still read
' as playing minutes later. While the card shows (no take-back on its way), it asks /screens/taken again every 12 s
' (takenTimer); the answer's words replace the card's when they differ (csTakenRefreshed), so it says "Your NAS hasn't
' heard from it since 03:09" once that screen goes quiet. A start, a take-back press and Back stop the asking.
sub onTakenAgain()
    if m.takenText = "" or m.taking or m.closing then return
    m.againSeq = m.startSeq
    csRequest("takenAgain", "GET", "/api/media/screens/taken", invalid)
end sub

sub onTakenAgainAnswer(r as object)
    if m.takenText = "" or m.taking or m.againSeq <> m.startSeq then return ' the card has gone, or a press is on its way
    text = ""
    if r.ok then text = csTakenClock(r.data, localNowSec(), clock24())
    words = csTakenRefreshed(m.takenText, text)
    if words = "" then
        m.takenTimer.control = "start" ' the same words (or none): the card stays as it is, and asks again
    else
        showTaken(words, m.takenSaid)
    end if
end sub

' Day 7: the card's spot goes to library health (the title page then warns), once a viewing for each spot. Kept running
' through Back (teardown), as the save is.
sub reportDamaged(spot as float, refused as boolean)
    mode = ""
    if m.info <> invalid then mode = csText(m.info.mode)
    report = csDamageReport(spot, refused, mode, rokuAgent())
    key = report.damaged_at.ToStr()
    if m.damageReported = invalid then m.damageReported = {}
    if m.damageReported.DoesExist(key) then return
    m.damageReported[key] = true
    csRequest("damage", "POST", "/api/media/" + m.mediaId.ToStr() + "/diagnostic", report)
end sub

function rokuAgent() as string
    di = CreateObject("roDeviceInfo")
    return "Roku " + di.GetModel() + " OS " + di.GetOSVersion().major + "." + di.GetOSVersion().minor
end function

function canSkipDamage() as boolean
    if m.damagedAt = invalid then return false
    return m.duration = invalid or m.duration <= 0 or m.damagedAt + 60 < m.duration - 10
end function

sub skipDamage()
    target = m.damagedAt + 60
    m.damagedAt = invalid
    m.choseToPlay = true ' the viewer chose to go on: it plays even after a pause
    m.position = target
    m.spinner.visible = true
    m.spinner.control = "start"
    m.loadingStatus.text = ""
    startSession(target)
end sub

sub finished()
    m.position = m.duration
    saveProgress(true)
    if m.nextEpisode <> invalid and not m.nextDismissed and not csNextWaits(m.nextEpisode) then
        if not askWatching() then playNext()
    else
        csNavigate({ type: "back" })
    end if
end sub

' Day 11 (clearstream-nas/docs/PLAY-NOW.md "Day 11: apps"): the point goes into the save line (csSaveOffer), which
' sends one at a time and keeps a point until the server takes it. Before, m.lastSaved moved as the request left, a
' failed save was never sent again, and in a stall saves went out side by side with no `observed_at`.
sub saveProgress(force as boolean)
    if m.keepSaved then return ' lost place: started blind from the start, so the saved place stays as it is
    if m.duration = invalid or m.duration <= 0 or m.mediaId = invalid then return
    if not m.started then return
    if not force and Abs(m.position - m.lastOffered) < m.SAVE_EVERY then return
    m.lastOffered = m.position
    ' Day 18 (item 3): the end once the Up next card is due (csWatchPoint); m.nextEpisode is set when it shows.
    position = csWatchPoint(m.position, m.duration, m.nextEpisode <> invalid, csUpNextLeft(m.duration, m.creditsAt, m.NEXT_BEFORE_END)) ' day 19: the credits
    at = csPlaceAt(m.lastPoint, m.mediaId, position, m.duration, nowSec()) ' Solid case 2: an unchanged place keeps its time
    m.lastPoint = { id: m.mediaId, position: position, duration: m.duration, at: at }
    point = csSavePoint(position, m.duration, at)
    if m.closing then
        ' Back: the closing point goes at once, as before, even past a save still on its way: this screen may not
        ' hear that one's answer once it is gone. Its observed_at keeps the older one from winning if it lands later.
        csRequest("saveclose", "PUT", savePath(), csSaveBody(point, m.clockOffset, nowSec()))
        return
    end if
    send = csSaveOffer(m.saveLine, point)
    if send <> invalid then sendSave(send)
end sub

sub sendSave(point as object)
    csRequest("save", "PUT", savePath(), csSaveBody(point, m.clockOffset, nowSec()))
end sub

function savePath() as string
    return "/api/playback/" + m.mediaId.ToStr()
end function

' The answer for the save on its way: the next point goes at once, or after the backoff when the server didn't take it.
sub onSaved(r as object)
    sent = m.saveLine.flight
    answer = csSaveAnswered(m.saveLine, r.ok, r.status)
    if r.ok and sent <> invalid then m.lastSaved = sent.position
    if m.closing then return ' Back sent the newest point itself (saveProgress)
    if answer.send <> invalid then sendSave(answer.send)
    if answer.retryIn > 0 then
        m.saveTimer.duration = answer.retryIn
        m.saveTimer.control = "start"
    end if
end sub

sub onSaveRetry()
    if m.closing then return
    point = csSaveRetry(m.saveLine)
    if point <> invalid then sendSave(point)
end sub

' This Roku's clock, whole seconds since 1970 (observed_at's base).
function nowSec() as integer
    return CreateObject("roDateTime").AsSeconds()
end function

' Day 12: this Roku's local clock (seconds since 1970 in its time zone) and its clock format, for the screens card's
' clock time (csTakenClock).
function localNowSec() as integer
    dt = CreateObject("roDateTime")
    dt.ToLocalTime()
    return dt.AsSeconds()
end function

function clock24() as boolean
    return CreateObject("roDeviceInfo").GetClockFormat() <> "12h"
end function

' Day 40 (clearstream-nas/docs/TRICKPLAY.md): the server's scrub thumbnails in Roku's own trickplay bar. Asked once
' per opening, after the first picture; the BIF itself is fetched by the Video node with the content's httpHeaders
' (the same Bearer token or cookie as the subtitles). A 202 (not drawn yet), 404, 401 or no answer: no thumbnails,
' everything else as before. csRequestOnce: a 401 here never signs this Roku out.
sub askTrickplay()
    if m.bifAsked or not csTrickplayWanted(m.info) then return
    m.bifAsked = true
    csRequestOnce("trickplay", "GET", "/api/media/" + m.mediaId.ToStr() + "/trickplay.json", invalid)
end sub

sub onTrickplay(r as object)
    m.bif = csTrickplayBif(m.global.server, r.status, r.data)
    if m.bif <> "" and m.video.content <> invalid then setBif(m.video.content)
end sub

sub setBif(content as object)
    content.hdBifUrl = m.bif
    content.fhdBifUrl = m.bif ' one 320x180 BIF (app/trickplay.py): an FHD Roku scales it
end sub

sub reportStart()
    mode = ""
    if m.info <> invalid then mode = csText(m.info.mode)
    agent = rokuAgent()
    csRequest("diag", "POST", "/api/media/" + m.mediaId.ToStr() + "/diagnostic", {
        event: "start", mode: mode, native: true, engine: "roku", greedy: false, position: m.position,
        audio_tracks: m.info.audio.Count(), agent: agent
    })
end sub

sub fail(text as string)
    stopSession()
    ' Round 1 (#835): the NAS's error wins over the lost-place card. With the card left up it covered the error and took
    ' its keys, and Play from the start or Try again waited on an answer (m.waiting) that had already failed.
    m.nasFailed = true
    m.savedTimer.control = "stop"
    m.lostShown = false
    m.lostPlace.visible = false
    m.loading.visible = true
    m.spinner.control = "stop"
    m.spinner.visible = false
    if text = "" then text = "This can't be played right now."
    m.loadingStatus.text = text + "  Press Back to return."
    m.loading.setFocus(true)
end sub

' ---------- next episode ----------

sub checkNext()
    if m.nextGroup.visible or m.nextDismissed or m.duration = invalid then return
    if m.duration < 120 then return
    askCredits()
    if m.duration - m.position > csUpNextLeft(m.duration, m.creditsAt, m.NEXT_BEFORE_END) then return ' day 19: at the credits
    m.nextEpisode = m.serverNext ' day 8: the server's, when it named one
    ' Day 9: the episode list's guess only when the server couldn't say (an older server, a failed ask, no answer yet).
    if m.nextEpisode = invalid and m.p.season <> invalid and not m.nextSaid then m.nextEpisode = csNextEpisode(m.ready, m.p.season, m.p.episode)
    if m.nextEpisode = invalid then return
    m.countdown = m.NEXT_COUNTDOWN
    m.nextTitle.text = "Next: " + csEpisodeLabel(m.nextEpisode.season, m.nextEpisode.episode)
    m.nextName.text = csNextName(m.nextEpisode) ' day 16: "· still downloading (40 %)" for one on its way
    m.nextGroup.visible = true
    m.nextGroup.setFocus(true)
    if csNextWaits(m.nextEpisode) then ' day 16: nothing of it to play yet: no countdown, nothing starts
        m.nextHint.text = csNextWaitHint()
        return
    end if
    if askWatching() then return
    updateNextHint()
    m.nextTimer.control = "start"
end sub

' Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 3): where this episode's closing credits start, asked
' in its last 660 seconds (the web's ask; the NAS samples the file's end once and keeps it), so Up next and the end's
' save come there when the server knows them (csUpNextLeft). A film has no Up next: never asked.
' Native credits (clearstream-nas/docs/NATIVE-CREDITS.md): day 19 asked once and kept any answer, so a first episode
' still downloading ({"start": null}) or one failed request meant no marker for the whole file. Now csCreditsAskNow asks
' again (one at a time, a minute apart, at most 10, not in the last 20 s) until a terminal answer (csCreditsTerminal).
sub askCredits()
    if csText(m.p.kind) = "movie" then return
    if type(m.credits) <> "roAssociativeArray" then m.credits = csCreditsAsks()
    now = nowSec()
    if not csCreditsAskNow(m.credits, m.duration - m.position, now) then return
    m.credits.asks = m.credits.asks + 1
    m.credits.asking = true
    m.credits.askedAt = now
    m.credits.path = "/api/media/" + m.mediaId.ToStr() + "/credits"
    csRequest("credits", "GET", m.credits.path, invalid)
end sub

' Native credits: an answer to askCredits. One for another file (or none asked) is dropped; a failed or inconclusive one
' is asked again by askCredits; a terminal one ends the asks, with its start when the server found the credits.
sub onCredits(r as object)
    if type(m.credits) <> "roAssociativeArray" or csText(r.path) <> csText(m.credits.path) then return ' a late answer
    m.credits.asking = false
    if not r.ok or not csCreditsTerminal(r.data) then return
    m.credits.done = true
    m.creditsAt = csCreditsStart(r.data)
end sub

sub updateNextHint()
    m.nextHint.text = "Starts in " + m.countdown.ToStr() + " s · OK: play now · Back: keep watching"
end sub

function askWatching() as boolean
    if m.unattended = invalid then return false
    if m.confirmNext <> true and m.unattended < 2 then return false
    m.confirmNext = true
    m.nextTimer.control = "stop"
    m.nextHint.text = "Still watching? OK: next episode"
    m.nextGroup.visible = true
    m.nextGroup.setFocus(true)
    return true
end function

sub onNextTick()
    if m.nextDismissed or askWatching() then return
    m.countdown = m.countdown - 1
    if m.countdown <= 0 then
        playNext()
    else
        updateNextHint()
    end if
end sub

sub playNext()
    m.nextTimer.control = "stop"
    e = m.nextEpisode
    if e = invalid then return
    if csNextWaits(e) then ' day 16: OK on a card that has nothing to play puts it away
        dismissNext()
        return
    end if
    subtitle = csEpisodeLabel(e.season, e.episode)
    if e.title <> "" then subtitle = subtitle + " · " + e.title
    csNavigate({ type: "replace", screen: "PlayerScreen", params: {
        mediaId: e.mediaId, title: m.p.title, subtitle: subtitle, position: csNextStartAt(e), unattended: m.unattended,
        kind: "series", titleId: m.p.titleId, season: e.season, episode: e.episode, ready: m.ready,
        audioWant: m.audioWant ' day 9 follow-up: the soundtrack chosen goes on (csPickAudio)
    } })
end sub

sub dismissNext()
    m.nextTimer.control = "stop"
    m.nextGroup.visible = false
    m.nextDismissed = true
    m.video.setFocus(true)
end sub

' ---------- audio and subtitles ----------

sub openTracks()
    if m.info = invalid then return
    m.trackChoices = []
    content = CreateObject("roSGNode", "ContentNode")
    for each a in m.info.audio
        mark = iif(a.index = m.audio, " (on)", "")
        addChoice(content, "Audio: " + csAudioLabel(a) + mark, { kind: "audio", index: a.index })
    end for
    addChoice(content, "Subtitles: Off" + iif(m.subtitle = "", " (on)", ""), { kind: "sub", track: "" })
    server = m.global.server
    for each s in m.subtitles
        name = server + "/api/media/" + m.mediaId.ToStr() + "/subtitles/" + s.id + ".vtt"
        addChoice(content, "Subtitles: " + csText(s.label) + iif(m.subtitle = name, " (on)", ""), { kind: "sub", track: name })
    end for
    m.trackList.content = content
    m.tracks.visible = true
    m.trackList.setFocus(true)
end sub

sub addChoice(content as object, text as string, choice as object)
    node = content.createChild("ContentNode")
    node.title = text
    m.trackChoices.Push(choice)
end sub

sub onTrackSelected()
    choice = m.trackChoices[m.trackList.itemSelected]
    closeTracks()
    if choice.kind = "audio" then
        if choice.index = m.audio then return
        ' The server's session carries one audio track: a new session at the same point switches it.
        m.audio = choice.index
        for each a in m.info.audio ' day 9 follow-up: Next plays the next episode in it too
            if a.index = choice.index then m.audioWant = csAudioWant(a)
        end for
        m.audioNote = ""
        m.position = m.video.position
        m.video.control = "stop"
        m.loadingStatus.text = "Switching audio..."
        startSession(m.position)
    else
        m.subtitle = choice.track
        if choice.track = "" then
            m.video.globalCaptionMode = "Off"
        else
            m.video.subtitleTrack = choice.track
            m.video.globalCaptionMode = "On"
        end if
    end if
end sub

sub closeTracks()
    m.tracks.visible = false
    m.video.setFocus(true)
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    m.unattended = 0
    if m.lostShown then return key <> "back" ' the card's list takes OK and Up/Down; Back leaves the player
    if m.takenText <> "" then
        if key = "OK" or key = "play" then
            takeBack()
            return true
        end if
        return false ' Back leaves the player
    end if
    if m.damagedAt <> invalid then
        if (key = "OK" or key = "play") and canSkipDamage() then
            skipDamage()
            return true
        end if
        return false ' Back leaves the player
    end if
    if m.tracks.visible then
        if key = "back" or key = "options" or key = "left" then
            closeTracks()
            return true
        end if
        return false
    end if
    if m.nextGroup.visible then
        if key = "OK" or key = "play" then
            playNext()
            return true
        else if key = "back" then
            dismissNext()
            return true
        end if
        return false
    end if
    if (key = "options" or key = "up") and m.started then
        openTracks()
        return true
    end if
    return false
end function

' Bug #26 (apps/roku/README.md "Bug #26: Get English subtitles"): the tracks this player offers. An `action` entry
' ("Get English subtitles") is a press the server runs only with the viewer's `at` (a 409 without it); this player has
' no press, so it is never offered as a track.
function csOfferedSubtitles(list as object) as object
    out = []
    for each s in list
        if type(s) = "roAssociativeArray" and s.action = invalid then out.Push(s)
    end for
    return out
end function
