// Adds the microphone to the Microsoft Store package's manifest.
//
// AI Chat has a microphone button (speech becomes text in the message box,
// on this PC, with the app's own Whisper; nothing is uploaded). A packaged
// app may only open the microphone if its manifest declares the
// `microphone` device capability; without it Windows refuses every request.
//
// electron-builder 24 writes the manifest from its own template, which
// declares runFullTrust only and has no setting for more. It calls this file
// (electron-builder.yml `appxManifestCreated`) with the manifest's path right
// after writing it, before makeappx packs it. scripts/build_msix.py then
// checks the capability is inside the finished package.

const { readFileSync, writeFileSync } = require('node:fs')

const MICROPHONE = '<DeviceCapability Name="microphone"/>'

/** The manifest with the microphone declared once, after every other
 *  capability (the schema puts DeviceCapability elements last). */
function addMicrophone(xml) {
  if (/<DeviceCapability\s+Name="microphone"\s*\/>/.test(xml)) return xml
  const close = xml.indexOf('</Capabilities>')
  if (close < 0) throw new Error('appxManifest: the manifest has no <Capabilities> block')
  const lineStart = xml.lastIndexOf('\n', close) + 1
  const indent = xml.slice(lineStart, close).match(/^\s*/)[0]
  return `${xml.slice(0, lineStart)}${indent}  ${MICROPHONE}\n${xml.slice(lineStart)}`
}

exports.addMicrophone = addMicrophone

exports.default = async function appxManifestCreated(path) {
  writeFileSync(path, addMicrophone(readFileSync(path, 'utf8')), 'utf8')
  console.log('  • appxManifestCreated: declared the microphone capability')
}
