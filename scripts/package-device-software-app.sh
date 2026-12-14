#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Package the iOS device slices the Kernarium application embeds when its GPU
# stack is the CPU rasterizer (UML_APPLE_GPU_SOFTWARE). That product has no
# KosmicKrisp, the Vulkan driver that needs Metal 4, and it carries no Linux
# runtime: the application this packages starts an Android guest alone, so
# KRuntime_6_18_4K is neither built nor embedded.
#
# Everything it consumes is a build product of this tree:
#   .build/kernarium-runtime-ios-device-android-4k   the Android runtime
#   .build/dependencies/apple-gpu-vulkan-experiment/ios-device-arm64
#                                                    the software GPU prefix
# and everything it writes is generated below .build.
#
# usage: scripts/package-device-software-app.sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
RUNTIME_TREE=${KERNARIUM_ANDROID_RUNTIME_TREE:-"$ROOT/.build/kernarium-runtime-ios-device-android-4k"}
GPU_PREFIX=${KERNARIUM_DEVICE_GPU_PREFIX:-"$ROOT/.build/dependencies/apple-gpu-vulkan-experiment/ios-device-arm64"}
OUTPUT=${KERNARIUM_XCFRAMEWORK_OUTPUT:-"$ROOT/.build/kernarium-xcframeworks"}
RUNTIME=KRuntime_Android_6_18_4K
MANIFESTS="$ROOT/Kernarium/PrivacyManifests"

fail()
{
	printf '%s\n' "package-device-software-app.sh: $*" >&2
	exit 1
}

for tool in xcodebuild cmake lipo strip otool nm; do
	command -v "$tool" >/dev/null 2>&1 || fail "required tool is unavailable: $tool"
done

RUNTIME_FRAMEWORK="$RUNTIME_TREE/Kernarium/Runtime/$RUNTIME.framework"
RUNTIME_SYMBOLS="$RUNTIME_TREE/Kernarium/Runtime/$RUNTIME.framework.dSYM"
GPU_FRAMEWORKS="$GPU_PREFIX/Frameworks"
GPU_SYMBOLS="$GPU_PREFIX/dSYMs"

[ -d "$RUNTIME_FRAMEWORK" ] || fail "missing runtime framework: $RUNTIME_FRAMEWORK"
[ -f "$RUNTIME_FRAMEWORK/$RUNTIME" ] || fail "missing runtime binary: $RUNTIME_FRAMEWORK/$RUNTIME"
[ "$(lipo -archs "$RUNTIME_FRAMEWORK/$RUNTIME")" = arm64 ] ||
	fail "runtime is not an arm64 slice"
# The device platform of a Mach-O carries platform 2; the Simulator's is 7.
for candidate in "$RUNTIME_FRAMEWORK/$RUNTIME" "$GPU_FRAMEWORKS"/*/*; do
	[ -f "$candidate" ] || continue
	file "$candidate" | grep -q 'Mach-O' || continue
	vtool -show-build "$candidate" 2>/dev/null | grep -q 'platform IOS' ||
		fail "not a device slice: $candidate"
	break
done

# HostBattery serves the runtime's battery provider; HostVideoEncoder its video
# encoder. The application links both, so both xcframeworks are required.
cmake --build "$RUNTIME_TREE" --target uml_video_encoder uml_host_battery >/dev/null ||
	fail "could not build the host archives"
HOST_BATTERY="$RUNTIME_TREE/darwin/platform/libuml_host_battery.a"
HOST_VIDEO_ENCODER="$RUNTIME_TREE/darwin/platform/libuml_video_encoder.a"
[ -f "$HOST_BATTERY" ] || fail "missing host battery archive: $HOST_BATTERY"
[ -f "$HOST_VIDEO_ENCODER" ] || fail "missing host video encoder archive: $HOST_VIDEO_ENCODER"

cmake -E make_directory "$OUTPUT"
OUTPUT=$(CDPATH= cd -- "$OUTPUT" && pwd -P)
STAGE=$(mktemp -d "$OUTPUT/.app-package.XXXXXX")
cleanup()
{
	[ -z "${STAGE:-}" ] || cmake -E remove_directory "$STAGE"
}
trap cleanup EXIT HUP INT TERM

# create_framework NAME FRAMEWORK SYMBOLS: an XCFramework of one device slice,
# with the slice's dSYM when the build made one. A framework that is not there
# is one this product does not carry, and Xcode embeds nothing for it.
create_framework()
{
	name=$1
	framework=$2
	symbols=$3
	[ -d "$framework" ] || return 0
	set -- -create-xcframework -framework "$framework"
	if [ -d "$symbols" ]; then
		set -- "$@" -debug-symbols "$symbols"
	fi
	xcodebuild "$@" -output "$STAGE/$name.xcframework" >/dev/null ||
		fail "could not create $name.xcframework"
	[ -f "$STAGE/$name.xcframework/Info.plist" ] ||
		fail "$name XCFramework was not created"
	printf '%s\n' "packaged $name.xcframework"
}

# install_manifest NAME MANIFEST: the privacy manifest goes into every slice.
install_manifest()
{
	for slice in "$STAGE/$1.xcframework"/*/"$1.framework"; do
		[ -d "$slice" ] || continue
		cp -- "$MANIFESTS/$2.xcprivacy" "$slice/PrivacyInfo.xcprivacy" ||
			fail "could not install the privacy manifest of $1"
	done
}

# strip_debug_maps NAME: the linker's debug map names the build host's paths;
# the dSYM the XCFramework carries keeps the symbols.
strip_debug_maps()
{
	for slice in "$STAGE/$1.xcframework"/*/"$1.framework"; do
		[ -f "$slice/$1" ] || continue
		file "$slice/$1" | grep -q 'Mach-O' || continue
		strip -S "$slice/$1" || fail "could not strip the debug map of $1"
	done
}

create_framework "$RUNTIME" "$RUNTIME_FRAMEWORK" "$RUNTIME_SYMBOLS"
create_framework MesaEGL "$GPU_FRAMEWORKS/MesaEGL.framework" \
	"$GPU_SYMBOLS/MesaEGL.framework.dSYM"
create_framework MesaGallium "$GPU_FRAMEWORKS/MesaGallium.framework" \
	"$GPU_SYMBOLS/MesaGallium.framework.dSYM"
create_framework KosmicKrisp "$GPU_FRAMEWORKS/KosmicKrisp.framework" \
	"$GPU_SYMBOLS/KosmicKrisp.framework.dSYM"

# create_archive NAME HEADER... -- ARCHIVE: a static host provider as a
# framework-shaped XCFramework, which is how the application's Frameworks
# phase carries it.
create_archive()
{
	name=$1
	shift
	headers="$STAGE/$name-headers"
	cmake -E make_directory "$headers"
	while [ "$1" != -- ]; do
		cp -- "$1" "$headers/"
		shift
	done
	shift
	xcodebuild -create-xcframework -library "$1" -headers "$headers" \
		-output "$STAGE/$name.xcframework" >/dev/null ||
		fail "could not create $name.xcframework"
	cmake -E remove_directory "$headers"
	printf '%s\n' "packaged $name.xcframework"
}
create_archive HostBattery "$ROOT/darwin/platform/host_battery.hpp" -- "$HOST_BATTERY"
create_archive HostVideoEncoder "$ROOT/darwin/platform/video_encoder.hpp" \
	"$ROOT/darwin/platform/video_decoder.hpp" -- "$HOST_VIDEO_ENCODER"

strip_debug_maps "$RUNTIME" MesaEGL MesaGallium KosmicKrisp
install_manifest "$RUNTIME" KRuntime
for name in MesaEGL MesaGallium KosmicKrisp; do
	[ ! -d "$STAGE/$name.xcframework" ] || install_manifest "$name" "$name"
done

for packaged in "$STAGE"/*.xcframework; do
	[ -d "$packaged" ] || continue
	name=$(basename -- "$packaged")
	rm -rf -- "$OUTPUT/$name"
	cp -R -- "$packaged" "$OUTPUT/$name" || fail "could not install $name"
done
printf '%s\n' "packaged device software frameworks in $OUTPUT"
ls -1 "$OUTPUT"
