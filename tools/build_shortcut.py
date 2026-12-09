"""Build the unsigned 'Save Idea' iOS Shortcut.

Sign it on a Mac before sharing:
    shortcuts sign --mode anyone --input "Save Idea unsigned.shortcut" --output "Save Idea.shortcut"

The capture token is asked for when the shortcut is added (import question),
so the downloadable file never contains it.
"""
import plistlib
import sys
import uuid

ENDPOINT = sys.argv[1] if len(sys.argv) > 1 else "https://reel-capture-production-8d7653d5.up.railway.app/capture"
OUT = sys.argv[2] if len(sys.argv) > 2 else "Save Idea unsigned.shortcut"
OBJ = "￼"


def uid():
    return str(uuid.uuid4()).upper()


def text(s):
    return {"Value": {"string": s, "attachmentsByRange": {}}, "WFSerializationType": "WFTextTokenString"}


def token_text(att):
    return {"Value": {"string": OBJ, "attachmentsByRange": {"{0, 1}": att}},
            "WFSerializationType": "WFTextTokenString"}


def attachment(att):
    return {"Value": att, "WFSerializationType": "WFTextTokenAttachment"}


def var(name):
    return {"Type": "Variable", "VariableName": name}


def output(u, name):
    return {"Type": "ActionOutput", "OutputUUID": u, "OutputName": name}


SHORTCUT_INPUT = {"Type": "ExtensionInput"}


def action(ident, **params):
    return {"WFWorkflowActionIdentifier": f"is.workflow.actions.{ident}", "WFWorkflowActionParameters": params}


def dict_field(items):
    return {"Value": {"WFDictionaryFieldValueItems": [
        {"WFItemType": 0, "WFKey": text(k), "WFValue": v} for k, v in items]},
        "WFSerializationType": "WFDictionaryFieldValue"}


u_token, u_get, u_name, u_md, u_rename = (uid() for _ in range(5))

actions = [
    # 0 - token (filled in by the import question)
    action("gettext", UUID=u_token, WFTextActionText=""),
    action("setvariable", WFVariableName="CaptureToken", WFInput=attachment(output(u_token, "Text"))),
    # 2 - send the link to the service
    action("downloadurl", UUID=u_get,
           WFURL=ENDPOINT, WFHTTPMethod="POST", WFHTTPBodyType="JSON", ShowHeaders=True,
           WFHTTPHeaders=dict_field([("X-Capture-Token", token_text(var("CaptureToken")))]),
           WFJSONValues=dict_field([("url", token_text(SHORTCUT_INPUT))])),
    # 3 - filename
    action("getvalueforkey", UUID=u_name, WFGetDictionaryValueType="Value",
           WFDictionaryKey="filename", WFInput=attachment(output(u_get, "Contents of URL"))),
    action("setvariable", WFVariableName="FileName", WFInput=attachment(output(u_name, "Dictionary Value"))),
    # 5 - note body
    action("getvalueforkey", UUID=u_md, WFGetDictionaryValueType="Value",
           WFDictionaryKey="markdown", WFInput=attachment(output(u_get, "Contents of URL"))),
    action("setitemname", UUID=u_rename, WFName=token_text(var("FileName")),
           WFInput=attachment(output(u_md, "Dictionary Value"))),
    # 7 - save into the vault (pick the vault folder once after adding)
    action("documentpicker.save", WFAskWhereToSave=False, WFSaveFileOverwrite=False,
           WFFileDestinationPath="Ideas/", WFInput=attachment(output(u_rename, "Renamed Item"))),
    action("notification", WFNotificationActionTitle="Save Idea",
           WFNotificationActionBody=token_text(var("FileName")), WFNotificationActionSound=False),
]

shortcut = {
    "WFWorkflowMinimumClientVersion": 900,
    "WFWorkflowMinimumClientVersionString": "900",
    "WFWorkflowClientVersion": "2605.0.5",
    "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4292093695, "WFWorkflowIconGlyphNumber": 59511},
    "WFWorkflowTypes": ["ActionExtension"],
    "WFWorkflowInputContentItemClasses": ["WFURLContentItem", "WFStringContentItem"],
    "WFWorkflowOutputContentItemClasses": [],
    "WFWorkflowNoInputBehavior": {"Name": "WFWorkflowNoInputBehaviorGetClipboard", "Parameters": {}},
    "WFWorkflowHasShortcutInputVariables": True,
    "WFWorkflowImportQuestions": [{
        "ActionIndex": 0, "Category": "Parameter", "ParameterKey": "WFTextActionText", "DefaultValue": "",
        "Text": "Paste your capture token (Railway > reel-capture > Variables > CAPTURE_TOKEN)",
    }],
    "WFQuickActionSurfaces": [],
    "WFWorkflowActions": actions,
}

with open(OUT, "wb") as f:
    plistlib.dump(shortcut, f, fmt=plistlib.FMT_BINARY)
print("wrote", OUT)
