import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// Release signing reads a keystore kept OUTSIDE the repository (see README "Signed release").
// Default: ~/.config/clearstream-apps/android/keystore.properties; override with CLEARSTREAM_SIGNING.
val signingFile = file(
    System.getenv("CLEARSTREAM_SIGNING")
        ?: "${System.getProperty("user.home")}/.config/clearstream-apps/android/keystore.properties",
)
val signing = Properties().apply { if (signingFile.isFile) signingFile.inputStream().use { load(it) } }

// Explicit Play TV opt-in. Never bake the household server into the public binary.
val publicTv = providers.gradleProperty("publicTv").map { it.toBooleanStrict() }.orElse(false).get()
val tvSuggestion = if (publicTv) "" else "http://192.168.1.12:8002"

android {
    namespace = "com.clearstream.android"
    compileSdk = 35
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "com.clearstream.android"
        minSdk = 24
        targetSdk = 35
        versionCode = if (publicTv) 2 else 1
        versionName = if (publicTv) "0.1.1" else "0.1.0"
        buildConfigField("boolean", "PUBLIC_TV", publicTv.toString())
        buildConfigField("String", "TV_SUGGESTION", "\"$tvSuggestion\"")
        // Day 34: the TV's own "Continue watching" row is built with -PhomeRow=true (README "Day 34"); off, the page's
        // publish/clear calls are ignored and nothing is written to the TV provider.
        buildConfigField("boolean", "HOME_ROW", (project.findProperty("homeRow") == "true").toString())
    }
    if (publicTv) {
        require(project.findProperty("homeRow") != "true") { "Public TV and homeRow use different manifests" }
        sourceSets.getByName("release").manifest.srcFile("src/publicTv/AndroidManifest.xml")
    }
    // ... and the row's clearstream://tv/play link comes with it, not in a build without the row
    if (project.findProperty("homeRow") == "true") {
        sourceSets.getByName("debug").manifest.srcFile("src/homeRow/AndroidManifest.xml")
        sourceSets.getByName("release").manifest.srcFile("src/homeRow/AndroidManifest.xml")
    }

    signingConfigs {
        if (signing.getProperty("storeFile") != null) {
            create("release") {
                storeFile = file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release")
        }
        debug {
            applicationIdSuffix = ".debug"
            // Bugfinder #154: a debug copy is the lab's (docs/TV-LAB.md), installed beside the family's app on a family
            // TV. It starts with an empty address, so a stray OK on the first screen can't connect it to production.
            buildConfigField("String", "TV_SUGGESTION", "\"\"")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
    }
    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
    }
}

dependencies {
    val media3 = "1.5.1"
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.compose.ui:ui-tooling-preview")
    debugImplementation("androidx.compose.ui:ui-tooling")
    implementation("androidx.tv:tv-material:1.0.0")
    implementation("androidx.tvprovider:tvprovider:1.1.0")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-process:2.8.7")
    implementation("androidx.core:core-ktx:1.15.0")

    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-exoplayer-hls:$media3")
    implementation("androidx.media3:media3-datasource-okhttp:$media3")
    implementation("androidx.media3:media3-session:$media3")
    implementation("androidx.media3:media3-ui:$media3")
    implementation("androidx.media3:media3-database:$media3")

    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("io.coil-kt:coil-compose:2.7.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.9.0")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
}
