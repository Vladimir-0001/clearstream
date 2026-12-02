' Clearstream for Roku. Deep link / brs-node test hooks: contentId=<mediaId> with mediaType=movie plays a file;
' (see README "Testing in brs-node").
sub main(args as dynamic)
    screen = CreateObject("roSGScreen")
    port = CreateObject("roMessagePort")
    screen.setMessagePort(port)
    g = screen.getGlobalNode()
    g.addFields({ server: "", cookie: "", csrf: "", username: "", password: "", token: "", hevc: false, launchArgs: {} })
    if args <> invalid then g.launchArgs = args
    scene = screen.CreateScene("MainScene")
    screen.show()
    input = CreateObject("roInput")
    input.setMessagePort(port)
    while true
        msg = wait(0, port)
        t = type(msg)
        if t = "roSGScreenEvent" then
            if msg.isScreenClosed() then return
        else if t = "roInputEvent" then
            ' Deep link while running (Roku search, ECP /input).
            info = msg.getInfo()
            if info <> invalid then scene.deepLink = info
        end if
    end while
end sub
