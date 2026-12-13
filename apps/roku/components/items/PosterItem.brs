sub init()
    m.frame = m.top.findNode("frame")
    m.tile = m.top.findNode("tile")
    m.art = m.top.findNode("art")
    m.fallback = m.top.findNode("fallback")
    m.bar = m.top.findNode("bar")
    m.barTrack = m.top.findNode("barTrack")
    m.caption = m.top.findNode("caption")
    m.caption2 = m.top.findNode("caption2")
    m.captionHeight = 64
end sub

sub onSize()
    w = m.top.width
    h = m.top.height - m.captionHeight
    if w <= 0 or h <= 0 then return
    m.frame.width = w + 12
    m.frame.height = h + 12
    m.frame.translation = [-6, -6]
    m.top.scaleRotateCenter = [w / 2, h / 2]
    m.tile.width = w
    m.tile.height = h
    m.art.width = w
    m.art.height = h
    m.fallback.width = w - 24
    m.fallback.height = h
    m.fallback.translation = [12, 0]
    m.barTrack.width = w
    m.barTrack.translation = [0, h - 6]
    m.bar.translation = [0, h - 6]
    m.caption.width = w
    m.caption.translation = [0, h + 12]
    m.caption2.width = w
    m.caption2.translation = [0, h + 38]
    layoutBar()
end sub

sub onContent()
    c = m.top.itemContent
    if c = invalid then return
    m.art.uri = c.hdPosterUrl
    m.fallback.text = c.title
    m.caption.text = c.shortDescriptionLine1
    m.caption2.text = c.shortDescriptionLine2
    layoutBar()
end sub

sub layoutBar()
    c = m.top.itemContent
    show = false
    if c <> invalid and c.cs <> invalid then
        item = c.cs
        if item.duration <> invalid and item.duration > 0 and item.position > 0 then
            show = true
            fraction = item.position / item.duration
            if fraction > 1 then fraction = 1
            m.bar.width = m.top.width * fraction
        end if
    end if
    m.bar.visible = show
    m.barTrack.visible = show
end sub

sub onFocus()
    focused = m.top.focusPercent
    if m.top.rowListHasFocus = false and m.top.gridHasFocus = false then focused = 0
    m.frame.opacity = focused
    if focused > 0.5 then
        m.caption.color = "0x5eead4FF"
    else
        m.caption.color = "0xF5F5F7FF"
    end if
    m.top.scale = [1 + 0.04 * focused, 1 + 0.04 * focused]
end sub
