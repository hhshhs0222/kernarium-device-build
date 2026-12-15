#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Emit a classic project.pbxproj for the Andarium application target.

Andarium ships its project as the JSON ``project.xcproj`` form, which Xcode 26
cannot open.  This converts the parts the device build needs -- the Andarium
application target, its sources, resources, embedded frameworks, the two local
Swift packages and the build settings -- into the older pbxproj format, so the
same tree builds on the hosted macOS images that still ship Xcode 26.

Run it from the repository root:

    python3 scripts/convert-andarium-project.py

It writes ``Andarium/Andarium.xcodeproj/project.pbxproj`` and a shared scheme.
Test targets, the preview application and the on-device system-image resource
stay out: a device build carries no test bundles and loads the guest system
from the application's Documents directory.
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_DIR = os.path.join(ROOT, "Andarium")
SOURCE = os.path.join(PROJECT_DIR, "Andarium.xcodeproj", "project.xcproj")
DESTINATION = os.path.join(PROJECT_DIR, "Andarium.xcodeproj", "project.pbxproj")
SCHEME = os.path.join(PROJECT_DIR, "Andarium.xcodeproj", "xcshareddata",
                      "xcschemes", "Andarium.xcscheme")
# Where the JSON project goes: outside the bundle, because Xcode scans the bundle
# for "*.xcproj" and would try to read the backup instead of the conversion.
BACKUP = os.path.join(PROJECT_DIR, "UpstreamProjectJSON", "project.xcproj")

# The product the device build makes.
TARGET = "Andarium"
PRODUCT_TYPE = "com.apple.product-type.application"

# Folder references the target compiles or copies.  A folder reference adds
# every file below it, which is what the JSON project's ``kind: folder`` means.
SOURCE_FOLDERS = [
    "Andarium/Shared",
    "Andarium/Live",
    "../GuestHost/Sources",
]
RESOURCE_FILES = [
    ("Localization/Localizable.xcstrings", "text.json.xcstrings"),
    ("Localization/InfoPlist.xcstrings", "text.json.xcstrings"),
    ("Localization/WhatsNew.xcstrings", "text.json.xcstrings"),
    ("Localization/JIT.xcstrings", "text.json.xcstrings"),
    ("Localization/Feedback.xcstrings", "text.json.xcstrings"),
    ("Localization/FollowX.xcstrings", "text.json.xcstrings"),
    ("Localization/AppShortcuts.xcstrings", "text.json.xcstrings"),
    ("Config/PrivacyInfo.xcprivacy", "text.xml"),
]
EMBEDDED_FRAMEWORKS = [
    "KRuntime_Android_6_18_4K",
    "MesaEGL",
    "MesaGallium",
]
LOCAL_PACKAGES = [
    ("AndariumCore", "AndariumCore", "AndariumCore"),
    ("GuestHostCore", "../GuestHost/Core", "GuestHostCore"),
]


def identifier(name):
    """A stable 24 character hexadecimal object identifier."""
    digest = 0x5EED
    for byte in name.encode():
        digest = (digest * 1099511628211 + byte) & 0xFFFFFFFFFFFFFFFF
    value = (digest ^ (digest >> 17)) & 0xFFFFFFFFFFFFFF
    return "%024X" % value


def read_project():
    if not os.path.exists(SOURCE) and not os.path.exists(BACKUP):
        # Already converted: the JSON project was moved aside by an earlier run
        # because Xcode 26 sees it first and refuses to read the folder.
        return None
    text = open(SOURCE if os.path.exists(SOURCE) else BACKUP, encoding="utf-8").read()
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    return json.loads(text)


def expand_settings(settings):
    """Split ``KEY[config=Name]`` entries into the two configurations."""
    base = {}
    per_config = {"Debug": {}, "Release": {}}
    for key, value in settings.items():
        match = re.match(r"^(.*)\[config=([A-Za-z]+)\]$", key)
        if match:
            name, config = match.groups()
            if config in per_config:
                per_config[config][name] = value
            continue
        base[key] = value
    return base, per_config


def quote(value):
    if isinstance(value, list):
        return "(\n" + "".join('\t\t\t\t"%s",\n' % item for item in value) + "\t\t\t)"
    text = str(value)
    # An unquoted OpenStep plist token takes letters, digits and _ . / $ : @
    # only; anything with + - ( ) { } = , or a space has to be quoted.
    if re.fullmatch(r"[A-Za-z0-9_./$:@]+", text) and text:
        return text
    return '"%s"' % text.replace("\\", "\\\\").replace('"', '\\"')


def build_settings_block(settings, indent="\t\t\t\t"):
    lines = []
    for key in sorted(settings):
        value = settings[key]
        if isinstance(value, list):
            lines.append('%s%s = (' % (indent, key))
            for item in value:
                lines.append('%s\t"%s",' % (indent, item))
            lines.append('%s);' % indent)
        else:
            # A conditional key such as EXCLUDED_ARCHS[sdk=iphonesimulator*] takes
            # brackets and an equals sign, so it has to be quoted as well.
            lines.append("%s%s = %s;" % (indent, quote(key), quote(value)))
    return "\n".join(lines)


def main():
    project = read_project()
    if project is None:
        if os.path.exists(DESTINATION):
            print("already converted:", DESTINATION)
            return 0
        raise SystemExit("no project source and no converted project")
    target = next(item for item in project["targets"] if item["name"] == TARGET)

    objects = []
    ids = {}

    def ident(key):
        if key not in ids:
            ids[key] = identifier(key)
        return ids[key]

    # File references -----------------------------------------------------
    file_refs = {}

    def file_ref(key, path, file_type="sourcecode", folder=False):
        object_id = ident("fileref:" + key)
        if object_id not in file_refs:
            if folder:
                body = ('\t\t%s /* %s */ = {isa = PBXFileReference; '
                        'lastKnownFileType = folder; path = "%s"; sourceTree = "<group>"; };'
                        % (object_id, os.path.basename(path), path))
            else:
                body = ('\t\t%s /* %s */ = {isa = PBXFileReference; '
                        'lastKnownFileType = %s; path = "%s"; sourceTree = "<group>"; };'
                        % (object_id, os.path.basename(path), file_type, path))
            file_refs[object_id] = body
            objects.append(body)
        return object_id

    # Xcode 26 adds the files below a synchronised folder by itself; a plain
    # folder reference in the sources phase compiles nothing any more.
    sync_groups = []
    for path in SOURCE_FOLDERS:
        object_id = ident("sync:" + path)
        sync_groups.append(object_id)
        objects.append(
            '\t\t%s /* %s */ = {\n\t\t\tisa = PBXFileSystemSynchronizedRootGroup;\n'
            '\t\t\tpath = "%s";\n\t\t\tsourceTree = "<group>";\n\t\t};'
            % (object_id, os.path.basename(path), path))
    resource_refs = [file_ref(path, path, file_type) for path, file_type in RESOURCE_FILES]
    framework_refs = []
    for name in EMBEDDED_FRAMEWORKS:
        path = "../.build/kernarium-xcframeworks/%s.xcframework" % name
        object_id = ident("fileref:xcf:" + name)
        body = ('\t\t%s /* %s.xcframework */ = {isa = PBXFileReference; '
                'lastKnownFileType = wrapper.xcframework; name = %s.xcframework; '
                'path = "%s"; sourceTree = "<group>"; };' % (object_id, name, name, path))
        file_refs[object_id] = body
        objects.append(body)
        framework_refs.append(object_id)

    xcconfig_ref = ident("fileref:xcconfig")
    file_refs[xcconfig_ref] = ('\t\t%s /* Andarium.xcconfig */ = {isa = PBXFileReference; '
                               'lastKnownFileType = text.xcconfig; path = Andarium.xcconfig; '
                               'sourceTree = "<group>"; };' % xcconfig_ref)

    product_ref = ident("fileref:product")
    product_body = ('\t\t%s /* Andarium.app */ = {isa = PBXFileReference; '
                    'explicitFileType = wrapper.application; includeInIndex = 0; '
                    'path = Andarium.app; sourceTree = BUILT_PRODUCTS_DIR; };' % product_ref)
    objects.append(product_body)

    # Build files ---------------------------------------------------------
    build_files = []
    source_build_ids = []

    resource_build_ids = []
    for object_id in resource_refs:
        build_id = ident("build:res:" + object_id)
        build_files.append('\t\t%s /* in Resources */ = {isa = PBXBuildFile; fileRef = %s; };'
                           % (build_id, object_id))
        resource_build_ids.append(build_id)

    framework_build_ids = []
    for object_id in framework_refs:
        build_id = ident("build:fwk:" + object_id)
        build_files.append(
            '\t\t%s /* in Embed Frameworks */ = {isa = PBXBuildFile; fileRef = %s; '
            'settings = {ATTRIBUTES = (CodeSignOnCopy, RemoveHeadersOnCopy, ); }; };'
            % (build_id, object_id))
        framework_build_ids.append(build_id)

    # Local Swift packages ------------------------------------------------
    package_refs = []
    package_products = []
    package_build_ids = []
    for product, path, package_name in LOCAL_PACKAGES:
        package_id = ident("package:" + path)
        package_refs.append(
            '\t\t%s /* XCLocalSwiftPackageReference "%s" */ = {\n'
            '\t\t\tisa = XCLocalSwiftPackageReference;\n'
            '\t\t\trelativePath = "%s";\n'
            '\t\t};' % (package_id, path, path))
        product_id = ident("package-product:" + product)
        package_products.append(
            '\t\t%s /* %s */ = {\n'
            '\t\t\tisa = XCSwiftPackageProductDependency;\n'
            '\t\t\tpackage = %s /* XCLocalSwiftPackageReference "%s" */;\n'
            '\t\t\tproductName = %s;\n'
            '\t\t};' % (product_id, product, package_id, path, product))
        build_id = ident("build:package:" + product)
        build_files.append(
            '\t\t%s /* %s in Frameworks */ = {isa = PBXBuildFile; '
            'productRef = %s /* %s */; };' % (build_id, product, product_id, product))
        package_build_ids.append(build_id)

    # Build phases --------------------------------------------------------
    def phase(key, isa, name, files, extra=""):
        object_id = ident("phase:" + key)
        body = ['\t\t%s /* %s */ = {\n\t\t\tisa = %s;\n\t\t\tbuildActionMask = 2147483647;\n'
                '\t\t\tfiles = (' % (object_id, name, isa)]
        for item in files:
            body.append("\t\t\t\t%s," % item)
        body.append("\t\t\t);\n%s\t\t\trunOnlyForDeploymentPostprocessing = 0;\n\t\t};"
                    % extra)
        objects.append("\n".join(body))
        return object_id

    def script_phase(key, name, script, inputs=None):
        object_id = ident("phase:" + key)
        body = ['\t\t%s /* %s */ = {\n\t\t\tisa = PBXShellScriptBuildPhase;\n'
                '\t\t\talwaysOutOfDate = 1;\n\t\t\tbuildActionMask = 2147483647;\n'
                '\t\t\tfiles = (\n\t\t\t);\n\t\t\tinputPaths = ('
                % (object_id, name)]
        for item in (inputs or []):
            body.append('\t\t\t\t"%s",' % item)
        body.append('\t\t\t);\n\t\t\tname = "%s";\n\t\t\toutputPaths = (\n\t\t\t);\n'
                    '\t\t\trunOnlyForDeploymentPostprocessing = 0;\n'
                    '\t\t\tshellPath = /bin/sh;\n\t\t\tshellScript = "%s";\n\t\t};'
                    % (name, script.replace("\\", "\\\\").replace('"', '\\"')
                       .replace("\n", "\\n")))
        objects.append("\n".join(body))
        return object_id

    embed_script = script_phase(
        "embed-kosmickrisp", "Embed KosmicKrisp (device only)",
        # The device build draws with the software rasteriser, so it carries no
        # KosmicKrisp: the embed step accepts the framework being absent.
        '"$SRCROOT/../Kernarium/scripts/embed-device-framework.sh" --optional '
        '"$SRCROOT/../.build/kernarium-xcframeworks/KosmicKrisp.xcframework"\n')
    aot_script = script_phase(
        "embed-aot", "Embed UmlArm64Aot (when packaged)",
        '"$SRCROOT/../Kernarium/scripts/embed-device-framework.sh" --optional '
        '"$SRCROOT/../.build/kernarium-xcframeworks/UmlArm64Aot.xcframework"\n')

    sources_phase = phase("sources", "PBXSourcesBuildPhase", "Sources", source_build_ids)
    frameworks_phase = phase("frameworks", "PBXFrameworksBuildPhase", "Frameworks",
                             package_build_ids)
    resources_phase = phase("resources", "PBXResourcesBuildPhase", "Resources",
                            resource_build_ids)
    embed_phase = phase("embed", "PBXCopyFilesBuildPhase", "Embed Frameworks",
                        framework_build_ids,
                        '\t\t\tdstPath = "";\n\t\t\tdstSubfolderSpec = 10;\n')

    # Groups --------------------------------------------------------------
    source_group = ident("group:sources")
    source_children = "\n".join("\t\t\t\t%s /* %s */," % (ref, os.path.basename(path))
                               for ref, path in zip(sync_groups, SOURCE_FOLDERS))
    objects.append(
        '\t\t%s /* Andarium */ = {\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n%s\n'
        '\t\t\t);\n\t\t\tsourceTree = "<group>";\n\t\t};' % (source_group, source_children))

    resource_group = ident("group:resources")
    resource_children = "\n".join(
        "\t\t\t\t%s /* %s */," % (ref, os.path.basename(path))
        for ref, (path, _) in zip(resource_refs, RESOURCE_FILES))
    objects.append(
        '\t\t%s /* Localization */ = {\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n%s\n'
        '\t\t\t);\n\t\t\tsourceTree = "<group>";\n\t\t};'
        % (resource_group, resource_children))

    framework_group = ident("group:frameworks")
    framework_children = "\n".join(
        "\t\t\t\t%s /* %s.xcframework */," % (ref, name)
        for ref, name in zip(framework_refs, EMBEDDED_FRAMEWORKS))
    objects.append(
        '\t\t%s /* Frameworks */ = {\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n%s\n'
        '\t\t\t);\n\t\t\tname = Frameworks;\n\t\t\tsourceTree = "<group>";\n\t\t};'
        % (framework_group, framework_children))

    products_group = ident("group:products")
    objects.append(
        '\t\t%s /* Products */ = {\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n'
        '\t\t\t\t%s /* Andarium.app */,\n\t\t\t);\n\t\t\tname = Products;\n'
        '\t\t\tsourceTree = "<group>";\n\t\t};' % (products_group, product_ref))

    main_group = ident("group:main")
    config_group = ident("group:config")
    objects.append(
        '\t\t%s = {\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n'
        '\t\t\t\t%s /* Andarium */,\n\t\t\t\t%s /* Localization */,\n'
        '\t\t\t\t%s /* Config */,\n\t\t\t\t%s /* Frameworks */,\n'
        '\t\t\t\t%s /* Products */,\n\t\t\t);\n\t\t\tsourceTree = "<group>";\n\t\t};'
        % (main_group, source_group, resource_group, config_group, framework_group,
           products_group))

    objects.append(
        '\t\t%s /* Config */ = {\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n'
        '\t\t\t\t%s /* Andarium.xcconfig */,\n\t\t\t);\n\t\t\tpath = Config;\n'
        '\t\t\tsourceTree = "<group>";\n\t\t};' % (config_group, xcconfig_ref))

    # Build configurations ------------------------------------------------
    project_base, project_configs = expand_settings(project["build-settings"])
    target_base, target_configs = expand_settings(target["build-settings"])

    def configuration(name, owner, settings, with_xcconfig):
        object_id = ident("config:%s:%s" % (owner, name))
        lines = ['\t\t%s /* %s */ = {\n\t\t\tisa = XCBuildConfiguration;\n'
                 '\t\t\tbuildSettings = {' % (object_id, name)]
        lines.append(build_settings_block(settings))
        lines.append('\t\t\t};')
        if with_xcconfig:
            lines.append('\t\t\tbaseConfigurationReference = %s /* Andarium.xcconfig */;'
                         % xcconfig_ref)
        lines.append('\t\t\tname = %s;\n\t\t};' % name)
        objects.append("\n".join(lines))
        return object_id

    project_config_ids = []
    target_config_ids = []
    for name in ("Debug", "Release"):
        merged = dict(project_base)
        merged.update(project_configs.get(name, {}))
        merged.setdefault("IPHONEOS_DEPLOYMENT_TARGET", "26.0")
        project_config_ids.append(configuration(name, "project", merged, False))

        settings = dict(target_base)
        settings.update(target_configs.get(name, {}))
        settings.setdefault("IPHONEOS_DEPLOYMENT_TARGET", "26.0")
        target_config_ids.append(configuration(name, "target", settings, True))

    project_config_list = ident("configlist:project")
    objects.append(
        '\t\t%s = {\n\t\t\tisa = XCConfigurationList;\n'
        '\t\t\tbuildConfigurations = (\n\t\t\t\t%s /* Debug */,\n'
        '\t\t\t\t%s /* Release */,\n\t\t\t);\n'
        '\t\t\tdefaultConfigurationIsVisible = 0;\n'
        '\t\t\tdefaultConfigurationName = Release;\n\t\t};'
        % (project_config_list, project_config_ids[0], project_config_ids[1]))

    target_config_list = ident("configlist:target")
    objects.append(
        '\t\t%s = {\n\t\t\tisa = XCConfigurationList;\n'
        '\t\t\tbuildConfigurations = (\n\t\t\t\t%s /* Debug */,\n'
        '\t\t\t\t%s /* Release */,\n\t\t\t);\n'
        '\t\t\tdefaultConfigurationIsVisible = 0;\n'
        '\t\t\tdefaultConfigurationName = Release;\n\t\t};'
        % (target_config_list, target_config_ids[0], target_config_ids[1]))

    # Target and project --------------------------------------------------
    target_id = ident("target:" + TARGET)
    product_dependency_lines = "\n".join(
        "\t\t\t\t%s /* %s */," % (ident("package-product:" + product), product)
        for product, _, _ in LOCAL_PACKAGES)
    phase_lines = "\n".join(
        "\t\t\t\t%s," % item for item in
        [sources_phase, frameworks_phase, resources_phase, embed_phase,
         embed_script, aot_script])
    objects.append(
        '\t\t%s /* %s */ = {\n\t\t\tisa = PBXNativeTarget;\n'
        '\t\t\tbuildConfigurationList = %s /* Build configuration list for '
        'PBXNativeTarget "%s" */;\n\t\t\tbuildPhases = (\n%s\n\t\t\t);\n'
        '\t\t\tbuildRules = (\n\t\t\t);\n\t\t\tdependencies = (\n\t\t\t);\n'
        '\t\t\tfileSystemSynchronizedGroups = (\n%s\n\t\t\t);\n'
        '\t\t\tname = %s;\n\t\t\tpackageProductDependencies = (\n%s\n\t\t\t);\n'
        '\t\t\tproductName = %s;\n\t\t\tproductReference = %s /* Andarium.app */;\n'
        '\t\t\tproductType = "%s";\n\t\t};'
        % (target_id, TARGET, target_config_list, TARGET, phase_lines,
           "\n".join("\t\t\t\t%s /* %s */," % (ref, os.path.basename(path))
                     for ref, path in zip(sync_groups, SOURCE_FOLDERS)),
           TARGET, product_dependency_lines, TARGET, product_ref, PRODUCT_TYPE))

    project_id = ident("project")
    package_lines = "\n".join(
        "\t\t\t\t%s /* XCLocalSwiftPackageReference \"%s\" */," % (ident("package:" + path), path)
        for _, path, _ in LOCAL_PACKAGES)
    objects.append(
        '\t\t%s /* Project object */ = {\n\t\t\tisa = PBXProject;\n'
        '\t\t\tattributes = {\n\t\t\t\tBuildIndependentTargetsInParallel = 1;\n'
        '\t\t\t\tLastSwiftUpdateCheck = 2600;\n\t\t\t\tLastUpgradeCheck = 2600;\n'
        '\t\t\t\tpreferredProjectObjectVersion = 77;\n'
        '\t\t\t};\n\t\t\tbuildConfigurationList = %s /* Build configuration list for '
        'PBXProject "Andarium" */;\n'
        '\t\t\tdevelopmentRegion = en;\n\t\t\thasScannedForEncodings = 0;\n'
        '\t\t\tknownRegions = (\n\t\t\t\ten,\n\t\t\t\tBase,\n\t\t\t);\n'
        '\t\t\tmainGroup = %s;\n\t\t\tpackageReferences = (\n%s\n\t\t\t);\n'
        '\t\t\tproductRefGroup = %s /* Products */;\n'
        '\t\t\tprojectDirPath = "";\n\t\t\tprojectRoot = "";\n'
        '\t\t\ttargets = (\n\t\t\t\t%s /* %s */,\n\t\t\t);\n\t\t};'
        % (project_id, project_config_list, main_group, package_lines,
           products_group, target_id, TARGET))

    header = ("// !$*UTF8*$!\n{\n\tarchiveVersion = 1;\n\tclasses = {\n\t};\n"
              "\tobjectVersion = 77;\n\tobjects = {\n\n")
    sections = "\n\n".join([
        "/* Begin PBXBuildFile section */\n" + "\n".join(build_files) +
        "\n/* End PBXBuildFile section */",
        "/* Begin PBXFileReference section */\n" + "\n".join(sorted(file_refs.values())) +
        "\n" + product_body + "\n/* End PBXFileReference section */",
        "/* Begin PBXGroup section */\n" + "\n".join(
            item for item in objects if "isa = PBXGroup" in item) +
        "\n/* End PBXGroup section */",
        "/* Begin PBXNativeTarget section */\n" + "\n".join(
            item for item in objects if "isa = PBXNativeTarget" in item) +
        "\n/* End PBXNativeTarget section */",
        "/* Begin PBXProject section */\n" + "\n".join(
            item for item in objects if "isa = PBXProject" in item) +
        "\n/* End PBXProject section */",
        "/* Begin PBXCopyFilesBuildPhase section */\n" + "\n".join(
            item for item in objects if "PBXCopyFilesBuildPhase" in item) +
        "\n/* End PBXCopyFilesBuildPhase section */",
        "/* Begin PBXFrameworksBuildPhase section */\n" + "\n".join(
            item for item in objects if "PBXFrameworksBuildPhase" in item) +
        "\n/* End PBXFrameworksBuildPhase section */",
        "/* Begin PBXResourcesBuildPhase section */\n" + "\n".join(
            item for item in objects if "PBXResourcesBuildPhase" in item) +
        "\n/* End PBXResourcesBuildPhase section */",
        "/* Begin PBXSourcesBuildPhase section */\n" + "\n".join(
            item for item in objects if "PBXSourcesBuildPhase" in item) +
        "\n/* End PBXSourcesBuildPhase section */",
        "/* Begin PBXFileSystemSynchronizedRootGroup section */\n" + "\n".join(
            item for item in objects if "PBXFileSystemSynchronizedRootGroup" in item) +
        "\n/* End PBXFileSystemSynchronizedRootGroup section */",
        "/* Begin PBXShellScriptBuildPhase section */\n" + "\n".join(
            item for item in objects if "PBXShellScriptBuildPhase" in item) +
        "\n/* End PBXShellScriptBuildPhase section */",
        "/* Begin XCBuildConfiguration section */\n" + "\n".join(
            item for item in objects if "isa = XCBuildConfiguration" in item) +
        "\n/* End XCBuildConfiguration section */",
        "/* Begin XCConfigurationList section */\n" + "\n".join(
            item for item in objects if "isa = XCConfigurationList" in item) +
        "\n/* End XCConfigurationList section */",
        "/* Begin XCLocalSwiftPackageReference section */\n" + "\n".join(package_refs) +
        "\n/* End XCLocalSwiftPackageReference section */",
        "/* Begin XCSwiftPackageProductDependency section */\n" + "\n".join(package_products) +
        "\n/* End XCSwiftPackageProductDependency section */",
    ])
    footer = ("\n\t};\n\trootObject = %s /* Project object */;\n}\n" % project_id)

    with open(DESTINATION, "w", encoding="utf-8") as handle:
        handle.write(header + sections + footer)

    # Xcode refuses a project bundle without its workspace, so write the one
    # Xcode would create for a project that has nothing to embed.
    workspace = os.path.join(PROJECT_DIR, "Andarium.xcodeproj", "project.xcworkspace")
    os.makedirs(workspace, exist_ok=True)
    with open(os.path.join(workspace, "contents.xcworkspacedata"), "w",
              encoding="utf-8") as handle:
        handle.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<Workspace\n   version = "1.0">\n'
                     '   <FileRef\n      location = "self:">\n'
                     '   </FileRef>\n</Workspace>\n')

    os.makedirs(os.path.dirname(SCHEME), exist_ok=True)
    with open(SCHEME, "w", encoding="utf-8") as handle:
        handle.write(SCHEME_TEMPLATE.replace("@ID@", target_id).replace("@NAME@", TARGET))

    # Xcode prefers the JSON project when both are present, so take it out of the
    # way; the conversion above is now the only project the folder carries.
    if os.path.exists(BACKUP):
        if os.path.exists(SOURCE):
            os.remove(SOURCE)
    else:
        os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
        os.replace(SOURCE, BACKUP)
    print("wrote", DESTINATION)
    print("wrote", SCHEME)


SCHEME_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<Scheme LastUpgradeVersion = "2600" version = "1.7">
   <BuildAction parallelizeBuildables = "YES" buildImplicitDependencies = "YES">
      <BuildActionEntries>
         <BuildActionEntry buildForTesting = "YES" buildForRunning = "YES" buildForProfiling = "YES" buildForArchiving = "YES" buildForAnalyzing = "YES">
            <BuildableReference
               BuildableIdentifier = "primary"
               BlueprintIdentifier = "@ID@"
               BuildableName = "@NAME@.app"
               BlueprintName = "@NAME@"
               ReferencedContainer = "container:Andarium.xcodeproj">
            </BuildableReference>
         </BuildActionEntry>
      </BuildActionEntries>
   </BuildAction>
   <LaunchAction buildConfiguration = "Release" selectedDebuggerIdentifier = "Xcode.DebuggerFoundation.Debugger.LLDB" selectedLauncherIdentifier = "Xcode.DebuggerFoundation.Launcher.LLDB" launchStyle = "0" useCustomWorkingDirectory = "NO" ignoresPersistentStateOnLaunch = "NO" debugDocumentVersioning = "YES" debugServiceExtension = "internal" allowLocationSimulation = "YES">
      <BuildableProductRunnable runnableDebuggingMode = "0">
         <BuildableReference
            BuildableIdentifier = "primary"
            BlueprintIdentifier = "@ID@"
            BuildableName = "@NAME@.app"
            BlueprintName = "@NAME@"
            ReferencedContainer = "container:Andarium.xcodeproj">
         </BuildableReference>
      </BuildableProductRunnable>
   </LaunchAction>
   <ProfileAction buildConfiguration = "Release" shouldUseLaunchSchemeArgsEnv = "YES" savedToolIdentifier = "" useCustomWorkingDirectory = "NO" debugDocumentVersioning = "YES">
      <BuildableProductRunnable runnableDebuggingMode = "0">
         <BuildableReference
            BuildableIdentifier = "primary"
            BlueprintIdentifier = "@ID@"
            BuildableName = "@NAME@.app"
            BlueprintName = "@NAME@"
            ReferencedContainer = "container:Andarium.xcodeproj">
         </BuildableReference>
      </BuildableProductRunnable>
   </ProfileAction>
   <AnalyzeAction buildConfiguration = "Release"/>
   <ArchiveAction buildConfiguration = "Release" revealArchiveInOrganizer = "YES"/>
</Scheme>
"""


if __name__ == "__main__":
    sys.exit(main())
