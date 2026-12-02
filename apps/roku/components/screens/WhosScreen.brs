' Day 22 (clearstream-nas/docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"). Left and right move
' (held keys repeat), OK picks, Back leaves the channel (MainScene: the stack's only screen). A person's own token is
' tried first (GET /api/auth/session as them, which is their use); one whose TV session ended leaves the list.

sub init()
    m.tilesGroup = m.top.findNode("tiles")
    m.note = m.top.findNode("note")
    m.index = 0
    m.picking = false
    m.top.observeField("focusedChild", "onFocusChange")
end sub

sub onParams()
    p = m.top.params
    if p = invalid or p.tiles = invalid then return
    paint(p.tiles)
end sub

function teardown(_params as object) as object
    csStopTasks()
    return {}
end function

' Back from Add a person: the list again, from the registry (a person added there is on it).
function resumed(_params as object) as object
    last = invalid
    kept = csWhoLoad()
    if kept <> invalid then last = kept.user
    who = ""
    if csText(m.global.cookie) <> "" or csText(m.global.token) <> "" then who = m.global.username
    paint(csWhoTiles(csPeopleLoad(), who, m.global.token, last))
    return {}
end function

sub paint(t as object)
    m.tiles = t.tiles
    m.index = t.focus
    m.tilesGroup.removeChildrenIndex(m.tilesGroup.getChildCount(), 0)
    m.nodes = []
    count = m.tiles.Count() + 1
    w = 220
    gap = 60
    x = (1920 - (count * w + (count - 1) * gap)) / 2
    for i = 0 to count - 1
        g = m.tilesGroup.createChild("Group")
        g.translation = [x + i * (w + gap), 0]
        circle = g.createChild("Poster")
        circle.width = 208
        circle.height = 208
        circle.translation = [6, 0]
        letter = g.createChild("Label")
        letter.width = 208
        letter.height = 208
        letter.translation = [6, 0]
        letter.horizAlign = "center"
        letter.vertAlign = "center"
        letter.font = "font:LargeBoldSystemFont"
        name = g.createChild("Label")
        name.width = w
        name.translation = [0, 226]
        name.horizAlign = "center"
        name.font = "font:MediumBoldSystemFont"
        if i < m.tiles.Count() then
            letter.text = csInitialOf(m.tiles[i].name)
            name.text = csPersonName(m.tiles[i].name)
        else
            letter.text = "+"
            name.text = "Add a person"
        end if
        m.nodes.Push({ circle: circle, letter: letter, name: name })
    end for
    show()
end sub

' Round tiles (images/person*.png, scripts/make-images.py): the focused one in the brand gradient inside a white
' ring, the others the raised grey, as the TV web app's .person tiles.
sub show()
    for i = 0 to m.nodes.Count() - 1
        n = m.nodes[i]
        on = (i = m.index)
        n.circle.uri = iif(on, "pkg:/images/person_on.png", "pkg:/images/person.png")
        n.letter.color = iif(on, "0x0b0b0fFF", "0xF4F4F5FF")
        n.name.color = iif(on, "0xFFFFFFFF", "0xA1A1AAFF")
    end for
end sub

sub pick()
    if m.picking then return
    if m.index >= m.tiles.Count() then
        csOpen("AddPersonScreen", {})
        return
    end if
    tile = m.tiles[m.index]
    if tile.current and tile.name = m.global.username then
        csNavigate({ type: "watchAs", name: tile.name, token: tile.token })
        return
    end if
    m.picking = true
    m.note.text = ""
    m.pickTile = tile
    csRequestAs("pick", "GET", "/api/auth/session", invalid, { server: m.global.server, token: tile.token })
end sub

sub onApiResponse(event as object)
    r = csTakeResponse(event)
    if r.id <> "pick" then return
    m.picking = false
    tile = m.pickTile
    if r.ok and type(r.data) = "roAssociativeArray" and csIsTrue(r.data.authenticated) then
        ' A password sign-in was this Roku's: it ends (MainScene watchAs), so nothing stays signed in unseen.
        endCookie = csText(m.global.token) = "" and csText(m.global.cookie) <> ""
        csNavigate({ type: "watchAs", name: csText(r.data.username), token: tile.token, endCookie: endCookie })
        return
    end if
    if r.status = 401 or (r.ok and type(r.data) = "roAssociativeArray") then
        csPeopleSave(csPeopleDrop(csPeopleLoad(), tile.token))
        resumed({})
        m.note.text = csGoneWords(tile.name)
        return
    end if
    m.note.text = r.error
end sub

sub onFocusChange()
    if m.top.hasFocus() then m.tilesGroup.setFocus(true)
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    if key = "left" and m.index > 0 then
        m.index = m.index - 1
    else if key = "right" and m.index < m.nodes.Count() - 1 then
        m.index = m.index + 1
    else if key = "OK" then
        pick()
    else if key = "back" then
        return false ' the channel's Exit (MainScene)
    else
        return true ' nothing else here: up, down, Options
    end if
    show()
    return true
end function
