plugins {
    id("com.android.application")
}

val repoRoot = project.projectDir.parentFile.parentFile.absolutePath.replace("\\", "/")
val rexSdkDir = (findProperty("rexSdkDir") as String?) ?: "$repoRoot/rexglue-sdk"

android {
    namespace = "com.nacho.revelations2"
    compileSdk = 35
    buildToolsVersion = "35.0.0"
    ndkVersion = "27.3.13750724"

    defaultConfig {
        applicationId = "com.nacho.revelations2"
        minSdk = 29
        targetSdk = 35
        versionCode = 14
        versionName = "beta1"

        ndk {
            abiFilters += "arm64-v8a"
        }

        externalNativeBuild {
            cmake {
                arguments += listOf(
                    // Cache-bust epoch: a fixed-key CI cache (never
                    // re-saved on exact hit) can restore a stale
                    // android/app/.cxx whose metadata AGP would trust,
                    // skipping reconfigure and compiling cache-restored
                    // debris (seen in the sibling Doritos port).
                    // Changing any cmake argument makes AGP wipe .cxx
                    // and reconfigure from scratch. Bump this number
                    // whenever the restored cache smells poisoned.
                    "-DREV2_CACHE_EPOCH=1",
                    "-DANDROID_STL=c++_shared",
                    "-DCMAKE_BUILD_TYPE=Release",
                    "-DREX_PROJECT_ROOT=$repoRoot",
                    "-DREXSDK_DIR=$rexSdkDir",
                    "-DREV2_GENERATED_DIR=$repoRoot/generated",
                )
                cppFlags += "-std=c++23"
            }
        }
    }

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.30.5"
        }
    }

    buildTypes {
        debug {
            isDebuggable = true
            isJniDebuggable = true
        }
        release {
            // Beta1: release de verdade (sem debuggable), mas
            // assinada com a chave debug de sempre -- e a mesma
            // assinatura da alfa13, entao instala por cima sem
            // desinstalar (save/cache/prefs ficam). Minify segue
            // desligado de proposito: R8 nao entra na virada pra
            // beta sem teste proprio (SDL/reflection nativa).
            isDebuggable = false
            isJniDebuggable = false
            isMinifyEnabled = false
            isShrinkResources = false
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    sourceSets {
        getByName("main").java.srcDir("$rexSdkDir/thirdparty/sdl3/android-project/app/src/main/java")
    }

    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }

    buildFeatures {
        buildConfig = false
        prefab = false
    }

    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}
