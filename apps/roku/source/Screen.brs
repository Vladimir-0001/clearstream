' Shared by every screen component (render thread): requests through ApiTask, navigation, content nodes.

' Starts a request; the screen's onApiResponse(event) receives response with .id = id.
sub csRequest(id as string, method as string, path as string, body as dynamic)
    csRequestShaped(id, method, path, body, invalid)
end sub

' Day 9: a request that keeps this sign-in (csSignInAgain): a 401 comes back to the screen as it is, with no sign-in
' again and no trip to the sign-in screen (csSignedOutBy). The take-back uses it.
sub csRequestOnce(id as string, method as string, path as string, body as dynamic)
    if m.tasks = invalid then m.tasks = {}
    task = CreateObject("roSGNode", "ApiTask")
    task.request = { id: id, method: method, path: path, body: body, shape: invalid, signInAgain: false }
    task.observeField("response", "onApiResponse")
    m.tasks[id] = task
    task.control = "RUN"
end sub

' Day 22: a request made as `session` (ApiTask), never signing in again with a password.
sub csRequestAs(id as string, method as string, path as string, body as dynamic, session as object)
    if m.tasks = invalid then m.tasks = {}
    task = CreateObject("roSGNode", "ApiTask")
    task.request = { id: id, method: method, path: path, body: body, shape: invalid, signInAgain: false, session: session }
    task.observeField("response", "onApiResponse")
    m.tasks[id] = task
    task.control = "RUN"
end sub

' Day 23: a GET that gives up after timeoutMs (status 0), as PlayerScreen's NAS-drop probe.
sub csRequestWithin(id as string, path as string, timeoutMs as integer)
    if m.tasks = invalid then m.tasks = {}
    task = CreateObject("roSGNode", "ApiTask")
    task.request = { id: id, method: "GET", path: path, body: invalid, shape: invalid, timeoutMs: timeoutMs }
    task.observeField("response", "onApiResponse")
    m.tasks[id] = task
    task.control = "RUN"
end sub

' shape: "continue" | "titles" | "library" | "catalog" | "picks" (see csShape) or invalid for the raw JSON.
sub csRequestShaped(id as string, method as string, path as string, body as dynamic, shape as dynamic)
    if m.tasks = invalid then m.tasks = {}
    task = CreateObject("roSGNode", "ApiTask")
    task.request = { id: id, method: method, path: path, body: body, shape: shape }
    task.observeField("response", "onApiResponse")
    m.tasks[id] = task
    task.control = "RUN"
end sub

' Called at the start of onApiResponse: returns the response and forgets the task.
function csTakeResponse(event as object) as object
    response = event.getData()
    if response = invalid then response = { ok: false, status: 0, error: csErrorText(0, ""), id: "" }
    if m.tasks <> invalid and response.id <> invalid and m.tasks.DoesExist(response.id) then
        m.tasks[response.id].unobserveField("response")
        m.tasks.Delete(response.id)
    end if
    ' A refused retry with the remembered password means the account is gone or its password changed.
    ' Day 9: not for a request that kept its sign-in (csRequestOnce): its screen says what happened.
    if csSignedOutBy(response) then csNavigate({ type: "signedOut", message: "Sign in again to keep watching." })
    return response
end function

sub csNavigate(action as object)
    m.top.action = action
end sub

sub csOpen(screen as string, params as object)
    m.top.action = { type: "open", screen: screen, params: params }
end sub

sub csToast(text as string)
    m.top.action = { type: "toast", text: text }
end sub

' Builds a ContentNode row of flat items (see csContinueItems); the item keeps its data in field "cs".
function csContentRow(title as string, items as object, wide as boolean) as object
    row = CreateObject("roSGNode", "ContentNode")
    row.title = title
    for each item in items
        node = row.createChild("ContentNode")
        node.title = item.title
        node.shortDescriptionLine1 = item.title
        node.shortDescriptionLine2 = item.subtitle
        art = item.poster
        if wide and item.backdrop <> "" then art = item.backdrop
        node.hdPosterUrl = art
        node.fhdPosterUrl = art
        node.addFields({ cs: item, wide: wide })
    end for
    return row
end function

' Clean up tasks still running when the screen closes.
sub csStopTasks()
    if m.tasks = invalid then return
    for each id in m.tasks
        m.tasks[id].unobserveField("response")
        m.tasks[id].control = "STOP"
    end for
    m.tasks = {}
end sub
