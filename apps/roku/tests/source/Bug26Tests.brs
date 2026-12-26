' Bug #26 (apps/roku/README.md "Bug #26: Get English subtitles"): the server lists "Get English subtitles" as an entry
' with `action: "find"` (tests/test_d38_get_subtitles.py PRESS). It is a press the server answers only with the viewer's
' `at`; this player has no press, so the entry is never a subtitle track (its .vtt would be a 409).

sub bug26Tests()
    listed = ParseJson("[{""id"":""find"",""language"":"""",""forced"":false,""default"":false,""action"":""find"",""label"":""Get English subtitles""},{""id"":""x1"",""language"":""fre"",""label"":""French"",""forced"":false,""default"":false,""action"":null}]")
    ids = []
    for each s in csOfferedSubtitles(listed)
        ids.Push(s.id)
    end for
    eq("bug 26: the press is not offered", ids, ["x1"])
    eq("bug 26: only the press: nothing offered", csOfferedSubtitles([listed[0]]).Count(), 0)
end sub
