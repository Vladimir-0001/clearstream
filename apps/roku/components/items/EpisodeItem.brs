sub init()
    m.bg = m.top.findNode("bg")
    m.edge = m.top.findNode("edge")
    m.name = m.top.findNode("name")
    m.state = m.top.findNode("state")
    m.overview = m.top.findNode("overview")
    m.bar = m.top.findNode("bar")
    m.barTrack = m.top.findNode("barTrack")
end sub

sub onContent()
    c = m.top.itemContent
    if c = invalid or c.cs = invalid then return
    e = c.cs
    m.name.text = e.episode.ToStr() + ".  " + e.title
    m.overview.text = e.overview
    ready = e.mediaId <> invalid
    m.name.color = iif(ready, "0xF0F0F4FF", "0x7A7A86FF")
    m.state.text = e.stateText
    show = ready and e.duration > 0 and e.position > 5
    m.bar.visible = show
    m.barTrack.visible = show
    if show then
        fraction = e.position / e.duration
        if fraction > 1 then fraction = 1
        m.bar.width = 1340 * fraction
    end if
end sub

sub onFocus()
    f = m.top.focusPercent
    if not m.top.listHasFocus then f = 0
    m.edge.opacity = f
    m.bg.color = iif(f > 0.5, "0x2a2a36FF", "0x1c1c24FF")
end sub

function iif(condition as boolean, a as dynamic, b as dynamic) as dynamic
    if condition then return a
    return b
end function
