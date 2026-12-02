sub init()
    m.rows = m.top.findNode("rows")
    m.status = m.top.findNode("status")
    m.backdrop = m.top.findNode("backdrop")
    m.heroTitle = m.top.findNode("heroTitle")
    m.heroMeta = m.top.findNode("heroMeta")
    m.heroText = m.top.findNode("heroText")
    m.menu = m.top.findNode("menu")
    m.rows.observeField("rowItemFocused", "onItemFocused")
    m.rows.observeField("rowItemSelected", "onItemSelected")
    m.menuItems = ["Search", "Refresh", "Switch person", "Sign out"] ' day 22: Who's watching? from here too
    m.menuIndex = 0
    m.inMenu = false
    buildMenu()
    m.data = {}
    m.pending = 0
    m.top.observeField("focusedChild", "onFocusChange")
end sub

sub onParams()
    load()
end sub

sub load()
    m.status.text = "Loading your rows..."
    m.data = {}
    m.built = false
    m.pending = 5
    csRequestShaped("continue", "GET", "/api/playback", invalid, "continue")
    ' Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps"): next episodes not on the NAS (csNextUpItems).
    csRequestShaped("nextup", "GET", "/api/playback/next-up", invalid, "nextup")
    csRequestShaped("mylist", "GET", "/api/entertainment/watchlist", invalid, "titles")
    csRequestShaped("library", "GET", "/api/library?sort=recent&page_size=24", invalid, "library")
    csRequestShaped("picks", "GET", "/api/entertainment/recommendations", invalid, "picks")
end sub

function teardown(_params as object) as object
    csStopTasks()
    return {}
end function

' Back from a title or the player: Continue watching may have changed.
function resumed(_params as object) as object
    csRequestShaped("continue-refresh", "GET", "/api/playback", invalid, "continue")
    csRequestShaped("nextup-refresh", "GET", "/api/playback/next-up", invalid, "nextup")
    return {}
end function

sub onApiResponse(event as object)
    r = csTakeResponse(event)
    if r.status = 401 then return
    if r.id = "continue-refresh" then
        if r.ok then refreshContinue(r.data)
        return
    end if
    if r.id = "nextup-refresh" then
        if r.ok then
            m.data.nextup = r.data
            if m.data.continue <> invalid then refreshContinue(m.data.continue)
        end if
        return
    end if
    m.pending = m.pending - 1
    if r.id = "nextup" then
        ' Day 17: an older server has no route (404): no next-up cards, and no error said for it.
        m.data.nextup = []
        if r.ok then m.data.nextup = r.data
    else if not r.ok then
        m.data[r.id] = []
        m.lastError = r.error
    else if r.id = "continue" then
        m.data.continue = r.data
    else if r.id = "mylist" then
        m.data.mylist = r.data
    else if r.id = "library" then
        m.data.library = r.data
    else if r.id = "picks" then
        m.data.foryou = r.data.foryou
        m.data.explore = r.data.explore
        m.data.personalized = r.data.personalized
    end if
    ' Recommendations come from the internet and can be slow: show local rows as soon as they are in.
    localReady = m.data.continue <> invalid and m.data.nextup <> invalid and m.data.mylist <> invalid and m.data.library <> invalid
    if not m.built and localReady then
        build()
    else if m.built and r.id = "picks" then
        appendPicks()
    end if
end sub

sub build()
    m.built = true
    content = CreateObject("roSGNode", "ContentNode")
    m.rowSizes = []
    addRow(content, "Continue watching", csMergeContinue(m.data.continue, m.data.nextup), true)
    addRow(content, "My List", m.data.mylist, false)
    addRow(content, "New in your library", m.data.library, false)
    if m.data.foryou <> invalid then appendPicksTo(content)
    applyContent(content)
end sub

sub appendPicks()
    content = m.rows.content
    if content = invalid then
        build()
        return
    end if
    before = content.getChildCount()
    appendPicksTo(content)
    if content.getChildCount() <> before then
        m.rows.rowItemSize = m.rowSizes
        m.rows.rowHeights = rowHeights()
    end if
    if before = 0 then applyContent(content)
end sub

sub appendPicksTo(content as object)
    label = "For you"
    if m.data.personalized = false then label = "Discover"
    addRow(content, label, m.data.foryou, false)
    addRow(content, "Something different", m.data.explore, false)
end sub

sub addRow(content as object, title as string, items as dynamic, wide as boolean)
    if items = invalid or items.Count() = 0 then return
    content.appendChild(csContentRow(title, items, wide))
    if wide then
        m.rowSizes.Push([384, 280])
    else
        m.rowSizes.Push([200, 364])
    end if
end sub

function rowHeights() as object
    heights = []
    for each size in m.rowSizes
        heights.Push(size[1] + 76)
    end for
    return heights
end function

sub applyContent(content as object)
    if content.getChildCount() = 0 then
        if m.lastError <> invalid then
            m.status.text = m.lastError + "  Press OK to try again."
        else
            m.status.text = "Nothing here yet. Add films from Clearstream on your phone or computer, then press OK to refresh."
        end if
        m.rows.visible = false
        m.heroTitle.text = "Welcome to Clearstream"
        m.heroMeta.text = ""
        m.heroText.text = ""
        return
    end if
    m.status.text = ""
    m.rows.visible = true
    m.rows.rowItemSize = m.rowSizes
    m.rows.rowHeights = rowHeights()
    m.rows.content = content
    if not m.inMenu then m.rows.setFocus(true)
    ' The hero always describes the focused card (the first one until the viewer moves).
    first = content.getChild(0).getChild(0)
    if first <> invalid then showHero(first.cs)
end sub

sub refreshContinue(items as object)
    content = m.rows.content
    if content = invalid then
        m.data.continue = items
        if m.data.mylist <> invalid and m.data.library <> invalid then build()
        return
    end if
    hasRow = content.getChildCount() > 0 and content.getChild(0).title = "Continue watching"
    m.data.continue = items
    cards = csMergeContinue(items, m.data.nextup) ' day 17: with the next episodes not on the NAS
    if cards.Count() = 0 and not hasRow then return
    ' Rebuild only this row; other rows (and their scroll positions) stay.
    if hasRow and cards.Count() > 0 then
        content.replaceChild(csContentRow("Continue watching", cards, true), 0)
    else
        build()
    end if
end sub

sub onItemFocused()
    m.lastFocus = m.rows.rowItemFocused
    item = focusedItem(m.rows.rowItemFocused)
    if item <> invalid then showHero(item)
end sub

function focusedItem(index as dynamic) as dynamic
    if index = invalid or m.rows.content = invalid then return invalid
    row = m.rows.content.getChild(index[0])
    if row = invalid then return invalid
    node = row.getChild(index[1])
    if node = invalid then return invalid
    return node.cs
end function

sub showHero(item as object)
    m.heroTitle.text = item.title
    m.heroMeta.text = csHeroMeta(item)
    m.heroText.text = item.description
    art = item.backdrop
    if art = "" then art = item.poster
    m.backdrop.uri = art
end sub

sub onItemSelected()
    item = focusedItem(m.rows.rowItemSelected)
    if item = invalid then return
    if item.action = "play" then
        csOpen("PlayerScreen", { mediaId: item.mediaId, title: item.title, subtitle: item.subtitle, position: item.position, kind: item.kind, titleId: item.titleId, season: item.season, episode: item.episode })
    else
        csOpen("TitleScreen", { kind: item.kind, titleId: item.titleId, title: item.title, upNext: item.upNext }) ' day 17 apps 2
    end if
end sub

' ---------- top menu ----------

sub buildMenu()
    x = 0
    m.menuLabels = []
    for each text in m.menuItems
        pill = m.menu.createChild("Rectangle")
        pill.color = "0x5eead4FF"
        pill.height = 52
        pill.width = Len(text) * 18 + 48
        pill.translation = [x, 0]
        pill.opacity = 0
        label = m.menu.createChild("Label")
        label.text = text
        label.font = "font:SmallBoldSystemFont"
        label.color = "0xE6E6EAFF"
        label.width = pill.width
        label.height = 52
        label.horizAlign = "center"
        label.vertAlign = "center"
        label.translation = [x, 0]
        m.menuLabels.Push({ pill: pill, label: label })
        x = x + pill.width + 16
    end for
    ' Right-align the menu with the rows' right edge.
    m.menu.translation = [1824 - (x - 16), 52]
end sub

sub showMenuFocus()
    for i = 0 to m.menuLabels.Count() - 1
        entry = m.menuLabels[i]
        on = m.inMenu and i = m.menuIndex
        entry.pill.opacity = iif(on, 1, 0)
        entry.label.color = iif(on, "0x0b0b0fFF", "0xE6E6EAFF")
    end for
end sub

sub menuSelect()
    choice = m.menuItems[m.menuIndex]
    if choice = "Search" then
        csOpen("SearchScreen", {})
    else if choice = "Refresh" then
        m.inMenu = false
        showMenuFocus()
        load()
    else if choice = "Switch person" then
        csNavigate({ type: "whos" })
    else if choice = "Sign out" then
        ' Day 22: takes this person off this Roku (MainScene personGone signs the session out); anyone else is asked for.
        csNavigate({ type: "signOut" })
    end if
end sub

' Back to the card the viewer left, even if the RowList also saw the key press.
sub leaveMenu()
    m.inMenu = false
    m.rows.setFocus(true)
    if m.lastFocus <> invalid then m.rows.jumpToRowItem = m.lastFocus
end sub

sub onFocusChange()
    if m.top.hasFocus() then
        if m.inMenu or not m.rows.visible then
            m.inMenu = true
            m.menu.setFocus(true)
            showMenuFocus()
        else
            m.rows.setFocus(true)
        end if
    end if
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    if m.inMenu then
        if key = "left" and m.menuIndex > 0 then
            m.menuIndex = m.menuIndex - 1
        else if key = "right" and m.menuIndex < m.menuItems.Count() - 1 then
            m.menuIndex = m.menuIndex + 1
        else if key = "OK" then
            menuSelect()
        else if (key = "down" or key = "back") and m.rows.visible then
            leaveMenu()
        else
            return key <> "back"
        end if
        showMenuFocus()
        return true
    end if
    if key = "up" then
        m.inMenu = true
        m.menu.setFocus(true)
        showMenuFocus()
        return true
    end if
    if key = "OK" and not m.rows.visible then
        load()
        return true
    end if
    if key = "options" then
        m.inMenu = true
        m.menuIndex = 0
        m.menu.setFocus(true)
        showMenuFocus()
        return true
    end if
    return false
end function
