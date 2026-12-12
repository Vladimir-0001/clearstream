plugins { id("com.android.application") }
android {
    namespace = "com.clearstream.probe.homerow"
    compileSdk = 35
    buildToolsVersion = "36.0.0"
    defaultConfig { applicationId = "com.clearstream.probe.homerow"; minSdk = 26; targetSdk = 30; versionCode = 1; versionName = "probe" }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
}
