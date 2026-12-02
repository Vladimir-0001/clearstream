sub init()
    m.top.functionName = "execute"
end sub

sub execute()
    req = m.top.request
    if req = invalid then req = {}
    if req.method = "LOGIN" then
        m.top.response = csLogin(req.server, req.username, req.password)
        return
    end if
    session = csSessionFromGlobal()
    ' Day 22: a request made as a given sign-in (Who's watching?: a person's token before they are chosen, or the
    ' password sign-in a switch ends), whatever the channel's session is by the time this runs.
    if type(req.session) = "roAssociativeArray" then session = req.session
    timeoutMs = 30000
    if req.timeoutMs <> invalid then timeoutMs = req.timeoutMs ' day 23: csRequestWithin
    result = csHttp(session, req.method, req.path, req.body, timeoutMs)
    ' Day 9: not for a request that keeps its own sign-in (`signInAgain: false`, the take-back; csSignInAgain).
    ' Day 22: never with a token: the saved password is another person's sign-in, never this person's.
    if csText(session.token) = "" and csSignInAgain(req, result.status, session.password) then
        login = csLogin(session.server, session.username, session.password)
        if login.ok then
            session = csSessionFromGlobal()
            result = csHttp(session, req.method, req.path, req.body, timeoutMs)
        end if
    end if
    result.id = req.id
    result.path = req.path
    result.signInAgain = not csIsFalse(req.signInAgain) ' csSignedOutBy: its own 401 is its screen's to say
    ' Shape big payloads here, on the Task thread: the render thread then copies and walks only what it shows.
    if result.ok and req.shape <> invalid then result.data = csShape(req.shape, result.data)
    m.top.response = result
end sub
