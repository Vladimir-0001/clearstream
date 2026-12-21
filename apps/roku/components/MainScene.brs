sub init()
    m.signal = m.top.findNode("signal")
    m.intro = m.top.findNode("intro")
    m.screens = m.top.findNode("screens")
    m.toast = m.top.findNode("toast")
    m.toastTimer = m.top.findNode("toastTimer")
    m.toastTimer.observeField("fire", "onToastDone")
    m.stack = []
    m.top.backgroundColor = "0x0b0b0fFF"
    m.top.backgroundUri = ""
    di = CreateObject("roDeviceInfo")
    ' HEVC in fMP4 (hvc1) lets the server copy HEVC instead of converting it; ask only if this Roku decodes Main 10.
    hevc = di.CanDecodeVideo({ Codec: "hevc", Profile: "main10", Container: "mp4" })
    m.global.hevc = (hevc <> invalid and hevc.result = true)
    session = csLoadSession()
    m.global.setFields(session)
    ' Day 22 (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): the person chosen here within 30
    ' minutes goes straight to Home; otherwise Who's watching? first (before any rows are asked for); nobody to offer:
    ' the sign-in. The ask comes back after 30 minutes without a key (onWhoTick), never in the player.
    m.di = di
    m.endTasks = []
    if hasSignIn() and csWhoStillHere(csWhoLoad(), session.username, csNowSeconds()) then
        csWhoSave(session.username, csNowSeconds())
        push("HomeScreen", {})
    else if not askWho() then
        push("SignInScreen", {})
    end if
    m.whoTimer = m.top.createChild("Timer")
    m.whoTimer.duration = 15
    m.whoTimer.repeat = true
    m.whoTimer.observeField("fire", "onWhoTick")
    m.whoTimer.control = "start"
    args = m.global.launchArgs
    if args.contentId = invalid or args.contentId = "" then
        m.signal.visible = true
        m.intro.control = "start"
        timer = m.top.findNode("signalEnd")
        timer.observeField("fire", "dismissIntro")
        timer.control = "start"
    end if
    onDeepLink()
end sub

sub dismissIntro()
    if m.signal.visible then
        m.signal.visible = false
        m.intro.control = "stop"
    end if
end sub

function hasSignIn() as boolean
    return csText(m.global.server) <> "" and (csText(m.global.cookie) <> "" or csText(m.global.token) <> "")
end function

function topName() as string
    if m.stack.Count() = 0 then return ""
    return m.stack.Peek().subtype()
end function

' Who's watching?, when this Roku has anyone to offer: true when it is shown.
function askWho() as boolean
    who = ""
    if hasSignIn() then who = m.global.username
    last = invalid
    kept = csWhoLoad()
    if kept <> invalid then last = kept.user
    t = csWhoTiles(csPeopleLoad(), who, m.global.token, last)
    if t.tiles.Count() = 0 then return false
    resetTo("WhosScreen", { tiles: t })
    return true
end function

' Every 15 s: a film playing is use (kept every minute); 30 minutes unused asks who's watching (SceneGraph has no channel-wide key
' hook, so the Roku asks once it has been left that long, not at the next key: the next person meets the question).
sub onWhoTick()
    kept = csWhoLoad()
    if kept = invalid then return
    now = csNowSeconds()
    idle = csWhoIdleFor(m.di.TimeSinceLastKeypress(), kept, now) ' review R1: a film played hands-free is use
    top = topName()
    if top = "PlayerScreen" then
        if csWhoPlaySave(kept, now) then csWhoSave(kept.user, now)
    else if csWhoDue(kept, idle, top) then
        askWho()
    else if idle < csWhoIdleSeconds() and top <> "WhosScreen" and top <> "AddPersonScreen" then
        at = now - idle
        if kept.at = invalid or at - Int(kept.at) > 15 then csWhoSave(kept.user, at)
    end if
end sub

' A sign-in this Roku no longer keeps: signed out on the server too (a request of its own, as that sign-in).
sub endSession(session as object)
    task = CreateObject("roSGNode", "ApiTask")
    task.request = { id: "end", method: "POST", path: "/api/auth/logout", body: invalid, signInAgain: false, session: session }
    task.control = "RUN"
    m.endTasks.Push(task)
    while m.endTasks.Count() > 8
        m.endTasks.Shift()
    end while
end sub

' The person picked on Who's watching? (or just added): their token becomes the channel's. `endCookie`: a password
' sign-in was the channel's; it ends, so nothing stays signed in unseen (the server's rule for a TV's jar).
sub watchAs(a as object)
    session = csLoadSession()
    if a.endCookie = true and session.cookie <> "" then
        endSession({ server: session.server, cookie: session.cookie, csrf: session.csrf, token: "" })
        session.cookie = ""
        session.csrf = ""
        session.password = ""
    end if
    if type(a.endTokens) = "roArray" then
        for each t in a.endTokens
            endSession({ server: session.server, token: t })
        end for
    end if
    session.username = a.name
    session.token = csText(a.token)
    csSaveSession(session)
    csWhoSave(a.name, csNowSeconds())
    resetTo("HomeScreen", {})
end sub

' This person is signed out here (Home's Sign out), or their sign-in was refused (`refused`: Settings → Devices on
' their phone, a password reset). Anyone else who linked this Roku is asked for; with nobody, the sign-in.
sub personGone(refused as boolean, message as string)
    session = csLoadSession()
    if not refused then endSession({ server: session.server, cookie: session.cookie, csrf: session.csrf, token: session.token })
    if session.token <> "" then
        csPeopleSave(csPeopleDrop(csPeopleLoad(), session.token))
        csSaveSession({ server: session.server, cookie: "", csrf: "", username: session.username, password: "", token: "" })
    else
        csClearSession(true)
    end if
    csWhoSave(invalid, 0)
    m.global.setFields({ cookie: "", token: "" })
    if not askWho() then resetTo("SignInScreen", { message: message })
end sub

function push(name as string, params as object) as object
    if m.stack.Count() > 0 then
        top = m.stack.Peek()
        top.visible = false
    end if
    screen = CreateObject("roSGNode", name)
    screen.observeField("action", "onAction")
    m.screens.appendChild(screen)
    m.stack.Push(screen)
    screen.params = params
    screen.setFocus(true)
    return screen
end function

sub pop()
    if m.stack.Count() <= 1 then return
    screen = m.stack.Pop()
    screen.unobserveField("action")
    screen.callFunc("teardown", {})
    m.screens.removeChild(screen)
    top = m.stack.Peek()
    top.visible = true
    top.setFocus(true)
    top.callFunc("resumed", {})
end sub

sub resetTo(name as string, params as object)
    while m.stack.Count() > 0
        screen = m.stack.Pop()
        screen.unobserveField("action")
        screen.callFunc("teardown", {})
        m.screens.removeChild(screen)
    end while
    push(name, params)
end sub

sub onAction(event as object)
    dismissIntro()
    action = event.getData()
    if action = invalid or action.type = invalid then return
    if action.type = "open" then
        push(action.screen, action.params)
    else if action.type = "replace" then
        if m.stack.Count() > 1 then
            screen = m.stack.Pop()
            screen.unobserveField("action")
            screen.callFunc("teardown", {})
            m.screens.removeChild(screen)
        end if
        push(action.screen, action.params)
    else if action.type = "back" then
        pop()
    else if action.type = "home" then
        if hasSignIn() then csWhoSave(m.global.username, csNowSeconds()) ' day 22: signed in here, so chosen here
        resetTo("HomeScreen", {})
    else if action.type = "signedOut" then
        personGone(true, action.message) ' day 22: whoever else linked this Roku first
    else if action.type = "signOut" then
        personGone(false, "You're signed out.")
    else if action.type = "whos" then
        if not askWho() then resetTo("SignInScreen", {})
    else if action.type = "watchAs" then
        watchAs(action)
    else if action.type = "toast" then
        showToast(action.text)
    end if
end sub

sub showToast(text as string)
    m.toast.text = text
    m.toast.visible = true
    m.toastTimer.control = "stop"
    m.toastTimer.control = "start"
end sub

sub onToastDone()
    m.toast.visible = false
end sub

' contentId = media id and mediaType = movie|episode plays a library file; contentId = tt... opens a title.
sub onDeepLink()
    if m.handlingLink = true then return
    args = m.top.deepLink
    if args = invalid or args.Count() = 0 then args = m.global.launchArgs
    if args = invalid or args.contentId = invalid or args.contentId = "" then return
    dismissIntro()
    if not hasSignIn() then return
    ' Day 22: a Roku asking who's watching plays nothing (the link may be the last person's film).
    if topName() = "WhosScreen" or topName() = "AddPersonScreen" then
        m.global.launchArgs = {}
        return
    end if
    id = args.contentId
    ' Clear both before touching deepLink: its onChange calls back into this sub.
    m.global.launchArgs = {}
    m.handlingLink = true
    m.top.deepLink = {}
    m.handlingLink = false
    if Left(id, 2) = "tt" then
        kind = "movie"
        if args.mediaType = "series" or args.mediaType = "season" or args.mediaType = "episode" then kind = "series"
        push("TitleScreen", { kind: kind, titleId: id })
    else
        push("PlayerScreen", { mediaId: Val(id), title: "", subtitle: "", position: -1 })
    end if
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    dismissIntro()
    if key = "back" then
        if m.stack.Count() > 1 then
            pop()
            return true
        end if
    end if
    return false
end function
