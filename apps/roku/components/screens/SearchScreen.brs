sub init()
    m.keyboard = m.top.findNode("keyboard")
    m.results = m.top.findNode("results")
    m.status = m.top.findNode("status")
    m.debounce = m.top.findNode("debounce")
    m.keyboard.observeField("text", "onText")
    m.debounce.observeField("fire", "search")
    m.results.observeField("rowItemSelected", "onSelected")
    m.query = ""
    m.seq = 0
    m.top.observeField("focusedChild", "onFocusChange")
end sub

sub onParams()
    m.keyboard.setFocus(true)
end sub

function teardown(_params as object) as object
    csStopTasks()
    return {}
end function

function resumed(_params as object) as object
    return {}
end function

sub onText()
    m.debounce.control = "stop"
    m.debounce.control = "start"
end sub

sub search()
    q = m.keyboard.text.Trim()
    if q = m.query then return
    m.query = q
    if Len(q) < 2 then
        m.results.visible = false
        m.status.visible = true
        m.status.text = "Type a title. Results from your library come first."
        return
    end if
    m.seq = m.seq + 1
    m.found = {}
    m.pending = 3
    m.status.text = "Searching..."
    enc = csUrlEncode(q)
    tag = m.seq.ToStr()
    csRequestShaped("library-" + tag, "GET", "/api/library?page_size=20&q=" + enc, invalid, "library")
    csRequestShaped("movie-" + tag, "GET", "/api/entertainment/catalog?kind=movie&q=" + enc, invalid, "catalog")
    csRequestShaped("series-" + tag, "GET", "/api/entertainment/catalog?kind=series&q=" + enc, invalid, "catalog")
end sub

sub onApiResponse(event as object)
    r = csTakeResponse(event)
    if r.status = 401 then return
    dash = Instr(1, r.id, "-")
    kind = Left(r.id, dash - 1)
    if Mid(r.id, dash + 1) <> m.seq.ToStr() then return ' an older query
    m.pending = m.pending - 1
    if r.ok then
        m.found[kind] = r.data
    else
        m.found[kind] = []
        m.lastError = r.error
    end if
    if m.pending = 0 then showResults()
end sub

sub showResults()
    content = CreateObject("roSGNode", "ContentNode")
    sizes = []
    for each entry in [["library", "In your library"], ["movie", "Films"], ["series", "Shows"]]
        items = m.found[entry[0]]
        if items <> invalid and items.Count() > 0 then
            content.appendChild(csContentRow(entry[1], items, false))
            sizes.Push([180, 334])
        end if
    end for
    if content.getChildCount() = 0 then
        m.results.visible = false
        m.status.visible = true
        if m.lastError <> invalid then
            m.status.text = m.lastError
        else
            m.status.text = "Nothing called " + Chr(34) + m.query + Chr(34) + ". Try fewer letters."
        end if
        return
    end if
    m.status.visible = false
    m.results.rowItemSize = sizes
    m.results.content = content
    m.results.visible = true
end sub

sub onSelected()
    index = m.results.rowItemSelected
    node = m.results.content.getChild(index[0]).getChild(index[1])
    item = node.cs
    if item.action = "play" then
        csOpen("PlayerScreen", { mediaId: item.mediaId, title: item.title, subtitle: item.subtitle, position: -1, kind: item.kind })
    else
        csOpen("TitleScreen", { kind: item.kind, titleId: item.titleId, title: item.title, upNext: item.upNext }) ' day 17 apps 2
    end if
end sub

sub onFocusChange()
    if m.top.hasFocus() then m.keyboard.setFocus(true)
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    if key = "right" and m.keyboard.isInFocusChain() and m.results.visible then
        m.results.setFocus(true)
        return true
    else if key = "left" and m.results.isInFocusChain() then
        m.keyboard.setFocus(true)
        return true
    end if
    return false
end function
