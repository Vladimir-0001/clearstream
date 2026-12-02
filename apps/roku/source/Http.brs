' HTTP for Task threads (and the brs-node tests). The session lives in m.global (server, cookie, csrf,
' username, password) and in the registry section "clearstream", so the viewer signs in once.

function csSessionFromGlobal() as object
    g = m.global
    if g = invalid then return csLoadSession()
    token = g.token
    if token = invalid then token = ""
    return { server: g.server, cookie: g.cookie, csrf: g.csrf, username: g.username, password: g.password, token: token }
end function

' Day 22: `token` is the Bearer token of the person chosen on Who's watching? (a code sign-in), "" for a password
' sign-in's cookie. With a token, requests carry `Authorization: Bearer` and no cookie (the server then takes no CSRF).
function csLoadSession() as object
    reg = CreateObject("roRegistrySection", "clearstream")
    session = { server: "", cookie: "", csrf: "", username: "", password: "", token: "" }
    for each key in session
        if reg.Exists(key) then session[key] = reg.Read(key)
    end for
    return session
end function

sub csSaveSession(session as object)
    reg = CreateObject("roRegistrySection", "clearstream")
    for each key in ["server", "cookie", "csrf", "username", "password", "token"]
        value = session[key]
        if value = invalid then value = ""
        reg.Write(key, value)
    end for
    reg.Flush()
    g = m.global
    if g <> invalid then g.setFields(session)
end sub

sub csClearSession(keepServer as boolean)
    session = csLoadSession()
    cleared = { server: "", cookie: "", csrf: "", username: session.username, password: "", token: "" }
    if keepServer then cleared.server = session.server
    csSaveSession(cleared)
end sub

' Day 22: the people who linked this Roku, [{name, token}] in link order (Api.brs csPeopleAdd), and who it is
' watching as, {user, at} (csWhoIdle). Both in the channel's registry, which only this channel reads.
function csPeopleLoad() as object
    reg = CreateObject("roRegistrySection", "clearstream")
    if not reg.Exists("people") then return []
    people = ParseJson(reg.Read("people"))
    if type(people) <> "roArray" then return []
    return people
end function

sub csPeopleSave(people as object)
    reg = CreateObject("roRegistrySection", "clearstream")
    reg.Write("people", FormatJson(people))
    reg.Flush()
end sub

function csWhoLoad() as dynamic
    reg = CreateObject("roRegistrySection", "clearstream")
    if not reg.Exists("who") then return invalid
    kept = ParseJson(reg.Read("who"))
    if type(kept) <> "roAssociativeArray" then return invalid
    return kept
end function

sub csWhoSave(user as dynamic, at as integer)
    reg = CreateObject("roRegistrySection", "clearstream")
    if user = invalid or user = "" then
        reg.Delete("who")
    else
        reg.Write("who", FormatJson({ user: user, at: at }))
    end if
    reg.Flush()
end sub

function csNowSeconds() as integer
    return CreateObject("roDateTime").AsSeconds()
end function

function csNewTransfer(url as string) as object
    xfer = CreateObject("roUrlTransfer")
    xfer.SetUrl(url)
    if LCase(Left(url, 8)) = "https://" then
        ' Tailscale HTTPS uses a public CA (Let's Encrypt); the Roku's common bundle covers it.
        xfer.SetCertificatesFile("common:/certs/ca-bundle.crt")
        xfer.InitClientCertificates()
    end if
    xfer.EnableEncodings(true)
    xfer.RetainBodyOnError(true)
    xfer.AddHeader("Accept", "application/json")
    return xfer
end function

' Returns { ok, status, data, error, headers }. method: GET, POST, PUT, DELETE. timeoutMs: day 23's drop probe waits 4 s.
function csHttp(session as object, method as string, path as string, body as dynamic, timeoutMs = 30000 as integer) as object
    if session.server = invalid or session.server = "" then
        return { ok: false, status: 0, data: invalid, error: "No server address yet.", headers: [] }
    end if
    url = csJoinUrl(session.server, path)
    xfer = csNewTransfer(url)
    port = CreateObject("roMessagePort")
    xfer.SetMessagePort(port)
    bearer = session.token <> invalid and session.token <> ""
    if bearer then
        xfer.AddHeader("Authorization", "Bearer " + session.token) ' day 22: the person chosen on Who's watching?
    else if session.cookie <> invalid and session.cookie <> "" then
        xfer.AddHeader("Cookie", session.cookie)
    end if
    if method <> "GET" then
        xfer.SetRequest(method)
        if not bearer and session.csrf <> invalid and session.csrf <> "" then xfer.AddHeader("X-CSRF-Token", session.csrf)
    end if
    payload = ""
    if body <> invalid then
        payload = FormatJson(body)
        xfer.AddHeader("Content-Type", "application/json")
    end if
    if method = "GET" then
        started = xfer.AsyncGetToString()
    else
        started = xfer.AsyncPostFromString(payload)
    end if
    if not started then return { ok: false, status: 0, data: invalid, error: csErrorText(0, ""), headers: [] }
    msg = wait(timeoutMs, port)
    if type(msg) <> "roUrlEvent" then
        xfer.AsyncCancel()
        return { ok: false, status: 0, data: invalid, error: "The server took too long to answer.", headers: [] }
    end if
    status = msg.GetResponseCode()
    text = msg.GetString()
    headers = msg.GetResponseHeadersArray()
    ' No connection: a real Roku reports a negative cURL code, brs-node a bodiless 503. The server's own 503s
    ' always carry a JSON detail.
    if status < 0 or (status = 503 and (text = invalid or text = "")) then status = 0
    data = invalid
    if text <> invalid and text <> "" then data = ParseJson(text)
    if status >= 200 and status < 300 then
        return { ok: true, status: status, data: data, error: "", headers: headers }
    end if
    return { ok: false, status: status, data: data, error: csErrorText(status, csErrorDetail(text), csErrorReason(text)), headers: headers }
end function

' POST /api/auth/login; on success stores the cookie, CSRF token and credentials.
function csLogin(server as string, username as string, password as string) as object
    server = csNormalizeServer(server)
    if server = "" then return { ok: false, status: 0, error: "Enter the server address first." }
    probe = { server: server, cookie: "", csrf: "" }
    result = csHttp(probe, "POST", "/api/auth/login", { username: username, password: password })
    if result.status = 401 then return { ok: false, status: 401, error: "That username and password didn't work." }
    if not result.ok then return { ok: false, status: result.status, error: result.error }
    cookie = csCookieFromHeaders(result.headers)
    if cookie = "" then
        return { ok: false, status: result.status, error: "The server didn't keep you signed in. Over plain http it needs CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN=true; or use its https address." }
    end if
    session = { server: server, cookie: cookie, csrf: result.data.csrf_token, username: username, password: password }
    csSaveSession(session)
    return { ok: true, status: result.status, error: "", username: result.data.username }
end function
