# kotlinx.serialization: keep generated serializers for the API models.
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.**
-keepclassmembers class com.clearstream.android.api.** {
    *** Companion;
    kotlinx.serialization.KSerializer serializer(...);
}
-keep,includedescriptorclasses class com.clearstream.android.api.**$$serializer { *; }
# Day 26: the TV page calls the shell's bridge by name (ClearstreamShell.exit / changeServer).
-keepclassmembers class com.clearstream.android.shell.TvShellActivity$Bridge {
    @android.webkit.JavascriptInterface <methods>;
}
