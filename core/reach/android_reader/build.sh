#!/bin/sh
# Rebuilds reader.jar from Reader.java. Needs a JDK and the Android SDK (platform 34). The
# two classes it borrows from the phone's own uiautomator.jar are only named here.
set -e
cd "$(dirname "$0")"
sdk="${ANDROID_HOME:-$LOCALAPPDATA/Android/Sdk}"
work=$(mktemp -d)
mkdir "$work/stubs" "$work/out"
cat > "$work/stubs/UiAutomationShellWrapper.java" <<'STUB'
package com.android.uiautomator.core;
public class UiAutomationShellWrapper {
    public void connect() {}
    public android.app.UiAutomation getUiAutomation() { return null; }
}
STUB
cat > "$work/stubs/AccessibilityNodeInfoDumper.java" <<'STUB'
package com.android.uiautomator.core;
public class AccessibilityNodeInfoDumper {
    public static void dumpWindowToFile(android.view.accessibility.AccessibilityNodeInfo root,
        java.io.File file, int rotation, int width, int height) {}
}
STUB
android="$sdk/platforms/android-34/android.jar"
javac --release 8 -Xlint:-options -cp "$android" -d "$work/stubs" "$work"/stubs/*.java
javac --release 8 -Xlint:-options -cp "$(cygpath -wp "$android:$work/stubs" 2>/dev/null || echo "$android:$work/stubs")" -d "$work/out" Reader.java
java -cp "$sdk/build-tools/34.0.0/lib/d8.jar" com.android.tools.r8.D8 --min-api 26 --output reader.jar "$work"/out/*.class
rm -rf "$work"
