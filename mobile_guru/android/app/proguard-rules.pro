# Keep constructors & members of Firebase/ML Kit ComponentRegistrars
# (R8 full-mode otherwise strips <init>() since they are instantiated via reflection)
-keep class * implements com.google.firebase.components.ComponentRegistrar {
    <init>();
    <methods>;
}
-keepclassmembers class * implements com.google.firebase.components.ComponentRegistrar {
    <init>();
    <methods>;
}

# Keep ML Kit & Google ML Kit plugin classes accessed via JNI / reflection / MethodChannel
-keep class com.google.mlkit.** { *; }
-keep class com.google_mlkit_commons.** { *; }
-keep class com.google_mlkit_face_detection.** { *; }
-keep class com.google.android.gms.vision.face.** { *; }
