import java.io.FileInputStream
import java.util.Properties

plugins {
    id("com.android.application")
    id("kotlin-android")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Release signing key — never in git. First found: $STOWMESH_KEY_PROPERTIES, android/key.properties,
// ~/.stowmesh/key.properties (storeFile, storePassword, keyAlias, keyPassword).
val keyFile = listOfNotNull(
    System.getenv("STOWMESH_KEY_PROPERTIES")?.let { file(it) },
    rootProject.file("key.properties"),
    File(System.getProperty("user.home"), ".stowmesh/key.properties"),
).firstOrNull { it.exists() }
val keyProperties = Properties().apply { keyFile?.let { f -> FileInputStream(f).use { load(it) } } }

android {
    namespace = "org.stowmesh.stowmesh_scanner"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = JavaVersion.VERSION_17.toString()
    }

    defaultConfig {
        applicationId = "org.stowmesh.scanner"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        if (keyFile != null) {
            create("release") {
                storeFile = keyFile.parentFile.resolve(keyProperties.getProperty("storeFile"))
                storePassword = keyProperties.getProperty("storePassword")
                keyAlias = keyProperties.getProperty("keyAlias")
                keyPassword = keyProperties.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = if (keyFile != null) {
                signingConfigs.getByName("release")
            } else {
                logger.warn("Stowmesh: no key.properties — the release APK is signed with the DEBUG key (tests only)")
                signingConfigs.getByName("debug")
            }
        }
    }
}

flutter {
    source = "../.."
}
