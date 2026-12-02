' Day 22: Add a person. POST /api/auth/device/start for a code, then POST /api/auth/device/poll every `interval` s with
' token: true (a Roku keeps Bearer tokens). Approved: the person joins this Roku's people (csPeopleAdd) and Home opens
' as them. Declined: a new code, saying so; expired (10 minutes, or the code is gone): a new one quietly. The NAS's busy
' disk is said while polling goes on. No QR code here (see the README's "Day 22" limits): the address and the code.

sub init()
    m.words = m.top.findNode("words")
    m.code = m.top.findNode("code")
    m.note = m.top.findNode("note")
    m.poll = m.top.findNode("poll")
    m.poll.observeField("fire", "onPollTimer")
    m.cancelled = false
    m.top.observeField("focusedChild", "onFocusChange")
end sub

sub onParams()
    askCode("")
end sub

function teardown(_params as object) as object
    m.cancelled = true
    m.poll.control = "stop"
    csStopTasks()
    return {}
end function

function resumed(_params as object) as object
    return {}
end function

sub askCode(said as string)
    m.said = said
    m.note.text = said
    m.words.text = "Getting a code..."
    m.code.text = ""
    m.deviceCode = ""
    csRequestAs("start", "POST", "/api/auth/device/start", { client: "Clearstream TV (Roku)" }, { server: m.global.server, token: "" })
end sub

sub onPollTimer()
    if m.cancelled or m.deviceCode = "" then return
    if csNowSeconds() >= m.deadline then
        askCode("")
        return
    end if
    csRequestAs("poll", "POST", "/api/auth/device/poll", { device_code: m.deviceCode, token: true }, { server: m.global.server, token: "" })
end sub

sub onApiResponse(event as object)
    r = csTakeResponse(event)
    if m.cancelled then return
    if r.id = "start" then
        if not r.ok or type(r.data) <> "roAssociativeArray" or csText(r.data.device_code) = "" then
            if r.status = 0 then
                m.words.text = r.error
            else
                m.words.text = "This TV couldn't get a code just now. Press Cancel and try again."
            end if
            return
        end if
        d = r.data
        m.deviceCode = d.device_code
        interval = 3
        if d.interval <> invalid and d.interval > 0 then interval = d.interval
        expires = 600
        if d.expires_in <> invalid and d.expires_in > 0 then expires = d.expires_in
        m.deadline = csNowSeconds() + expires
        m.poll.duration = interval
        where = csText(d.verification_uri)
        if where = "" then where = m.global.server + "/#link"
        m.words.text = "On their phone, open " + where + " and enter"
        m.code.text = csText(d.user_code)
        m.poll.control = "start"
        return
    end if
    if r.id <> "poll" then return
    act = csDevicePollAct(r.status, r.data)
    if act = "ok" then
        added = csPeopleAdd(csPeopleLoad(), csText(r.data.username), r.data.token)
        csPeopleSave(added.people)
        endCookie = csText(m.global.token) = "" and csText(m.global.cookie) <> ""
        csNavigate({ type: "watchAs", name: csText(r.data.username), token: r.data.token, endTokens: added.dropped, endCookie: endCookie })
        return
    else if act = "denied" then
        askCode("The phone said no. Here is a new code.")
        return
    else if act = "expired" then
        askCode("")
        return
    end if
    m.note.text = iif(act = "busy", "Your NAS is busy writing to its disk. This TV keeps checking...", m.said)
    m.poll.control = "start"
end sub

sub onFocusChange()
    if m.top.hasFocus() then m.top.findNode("cancel").setFocus(true)
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    if key = "OK" then
        csNavigate({ type: "back" })
        return true
    end if
    return false ' Back: MainScene returns to Who's watching?
end function
