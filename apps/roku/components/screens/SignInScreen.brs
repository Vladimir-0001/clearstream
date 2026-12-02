sub init()
    m.fieldsGroup = m.top.findNode("fields")
    m.message = m.top.findNode("message")
    m.errorLabel = m.top.findNode("error")
    m.rows = [
        { id: "server", label: "Server address", value: "", secret: false },
        { id: "username", label: "Username", value: "", secret: false },
        { id: "password", label: "Password", value: "", secret: true },
        { id: "submit", label: "Sign in", value: "", secret: false }
    ]
    m.index = 0
    m.busy = false
    session = csLoadSession()
    m.rows[0].value = session.server
    m.rows[1].value = session.username
    build()
    m.top.observeField("focusedChild", "onFocusChange")
end sub

sub onParams()
    p = m.top.params
    if p <> invalid and p.message <> invalid then m.message.text = p.message
    ' Start on the first empty field.
    for i = 0 to 2
        v = m.rows[i].value
        if v = "" then
            m.index = i
            exit for
        end if
        m.index = i + 1
    end for
    show()
end sub

function teardown(_params as object) as object
    csStopTasks()
    return {}
end function

function resumed(_params as object) as object
    return {}
end function

sub build()
    y = 0
    for each row in m.rows
        bg = m.fieldsGroup.createChild("Rectangle")
        bg.translation = [0, y]
        bg.width = 900
        bg.height = 96
        title = m.fieldsGroup.createChild("Label")
        title.translation = [28, y + 10]
        title.width = 840
        title.font = "font:SmallestSystemFont"
        value = m.fieldsGroup.createChild("Label")
        value.translation = [28, y + 42]
        value.width = 840
        value.font = "font:SmallBoldSystemFont"
        row.bg = bg
        row.title = title
        row.valueLabel = value
        if row.id = "submit" then
            bg.height = 80
            bg.width = 300
            value.translation = [0, y + 22]
            value.width = 300
            value.horizAlign = "center"
            title.visible = false
        end if
        y = y + 112
    end for
end sub

sub show()
    for i = 0 to m.rows.Count() - 1
        row = m.rows[i]
        on = (i = m.index)
        row.bg.color = iif(on, "0x5eead4FF", "0x1c1c24FF")
        row.title.color = iif(on, "0x0b0b0fFF", "0x9A9AA6FF")
        row.valueLabel.color = iif(on, "0x0b0b0fFF", "0xF0F0F4FF")
        row.title.text = row.label
        if row.id = "submit" then
            row.valueLabel.text = iif(m.busy, "Signing in...", "Sign in")
        else if row.secret and row.value <> "" then
            row.valueLabel.text = String(Len(row.value), "•")
        else if row.value = "" then
            row.valueLabel.text = "Press OK to type"
        else
            row.valueLabel.text = row.value
        end if
    end for
end sub

sub openKeyboard()
    row = m.rows[m.index]
    dlg = CreateObject("roSGNode", "StandardKeyboardDialog")
    dlg.title = row.label
    if row.id = "server" then
        dlg.message = ["For example 192.168.1.20:8000 (http:// is added for you) or https://name.example.ts.net"]
    end if
    dlg.text = row.value
    dlg.buttons = ["OK", "Cancel"]
    if row.secret then dlg.textEditBox.secureMode = true
    dlg.observeField("buttonSelected", "onKeyboardButton")
    dlg.observeField("wasClosed", "onKeyboardClosed")
    m.dialog = dlg
    m.top.getScene().dialog = dlg
end sub

sub onKeyboardButton()
    dlg = m.dialog
    if dlg = invalid then return
    if dlg.buttonSelected = 0 then
        m.rows[m.index].value = dlg.text.Trim()
        if m.index < 3 then m.index = m.index + 1
    end if
    dlg.close = true
    m.dialog = invalid
    show()
    m.fieldsGroup.setFocus(true)
end sub

sub onKeyboardClosed()
    m.dialog = invalid
    m.fieldsGroup.setFocus(true)
end sub

sub submit()
    if m.busy then return
    server = csNormalizeServer(m.rows[0].value)
    if server = "" then
        m.errorLabel.text = "Enter the server address first."
        m.index = 0
        show()
        return
    end if
    if m.rows[1].value = "" or m.rows[2].value = "" then
        m.errorLabel.text = "Enter your username and password."
        return
    end if
    m.errorLabel.text = ""
    m.busy = true
    show()
    task = CreateObject("roSGNode", "ApiTask")
    task.request = { id: "login", method: "LOGIN", server: server, username: m.rows[1].value, password: m.rows[2].value }
    task.observeField("response", "onLogin")
    m.loginTask = task
    task.control = "RUN"
end sub

sub onLogin(event as object)
    r = event.getData()
    m.busy = false
    m.loginTask = invalid
    if r.ok then
        csNavigate({ type: "home" })
        return
    end if
    m.errorLabel.text = r.error
    show()
end sub

sub onFocusChange()
    if m.top.hasFocus() then m.fieldsGroup.setFocus(true)
    show()
end sub

function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    if key = "up" and m.index > 0 then
        m.index = m.index - 1
    else if key = "down" and m.index < m.rows.Count() - 1 then
        m.index = m.index + 1
    else if key = "OK" then
        if m.rows[m.index].id = "submit" then
            submit()
        else
            openKeyboard()
        end if
    else if key = "play" then
        submit()
    else
        return false
    end if
    show()
    return true
end function
