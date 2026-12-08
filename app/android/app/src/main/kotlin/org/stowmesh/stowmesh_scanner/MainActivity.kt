package org.stowmesh.stowmesh_scanner

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.os.Bundle
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel

/**
 * Scans from a built-in scanner (Zebra DataWedge) arrive as a broadcast intent and go to Flutter over an
 * EventChannel. On start the app creates its own DataWedge profile: intent output on, keystroke output off,
 * so the scan does not depend on which field has focus. Devices without DataWedge ignore the intent.
 */
class MainActivity : FlutterActivity() {
    private var sink: EventChannel.EventSink? = null

    // What DataWedge answered: its version and the result of creating our profile. A managed device (MDM) may
    // refuse the profile; the scanner test screen shows this, so nobody has to guess why scans do not arrive.
    private var dwVersion: String? = null
    private var dwProfile: String? = null
    private var dwCodes: List<String> = emptyList()

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val data = intent.getStringExtra("com.symbol.datawedge.data_string") ?: return
            val type = intent.getStringExtra("com.symbol.datawedge.label_type")
            sink?.success(mapOf("data" to data, "type" to type))
        }
    }

    private val resultReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            intent.getBundleExtra("$DW.RESULT_GET_VERSION_INFO")?.let { dwVersion = it.getString("DATAWEDGE") }
            if (intent.getStringExtra("COMMAND_IDENTIFIER") == PROFILE_COMMAND) {
                dwProfile = intent.getStringExtra("RESULT")
                val info = intent.getBundleExtra("RESULT_INFO")
                dwCodes = info?.keySet()?.flatMap { key ->
                    @Suppress("DEPRECATION")
                    when (val v = info.get(key)) {
                        is String -> listOf(v)
                        is Array<*> -> v.map { "$it" }
                        else -> emptyList()
                    }
                } ?: emptyList()
            }
        }
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        EventChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL).setStreamHandler(
            object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, events: EventChannel.EventSink) {
                    sink = events
                }

                override fun onCancel(arguments: Any?) {
                    sink = null
                }
            })
        // Built-in scanner = Zebra (DataWedge); other phones use the camera unless a keyboard scanner scans.
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, DEVICE_CHANNEL).setMethodCallHandler { call, result ->
            when (call.method) {
                "hasScanner" -> result.success(Build.MANUFACTURER.contains("zebra", ignoreCase = true))
                "dataWedge" -> result.success(
                    if (dwVersion == null && dwProfile == null) null
                    else mapOf("version" to dwVersion, "profile" to dwProfile, "codes" to dwCodes)
                )
                else -> result.notImplemented()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        register(receiver, IntentFilter(SCAN_ACTION).apply { addCategory(Intent.CATEGORY_DEFAULT) })
        register(resultReceiver, IntentFilter("$DW.RESULT_ACTION").apply { addCategory(Intent.CATEGORY_DEFAULT) })
        configureDataWedge()
        sendBroadcast(Intent("$DW.ACTION").putExtra("$DW.GET_VERSION_INFO", ""))
    }

    private fun register(r: BroadcastReceiver, filter: IntentFilter) {
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(r, filter, Context.RECEIVER_EXPORTED)
        } else {
            @Suppress("UnspecifiedRegisterReceiverFlag")
            registerReceiver(r, filter)
        }
    }

    override fun onDestroy() {
        unregisterReceiver(receiver)
        unregisterReceiver(resultReceiver)
        super.onDestroy()
    }

    private fun configureDataWedge() {
        val app = Bundle().apply {
            putString("PACKAGE_NAME", packageName)
            putStringArray("ACTIVITY_LIST", arrayOf("*"))
        }
        val barcode = Bundle().apply {
            putString("PLUGIN_NAME", "BARCODE")
            putString("RESET_CONFIG", "true")
            putBundle("PARAM_LIST", Bundle().apply { putString("scanner_input_enabled", "true") })
        }
        val intentOut = Bundle().apply {
            putString("PLUGIN_NAME", "INTENT")
            putString("RESET_CONFIG", "true")
            putBundle("PARAM_LIST", Bundle().apply {
                putString("intent_output_enabled", "true")
                putString("intent_action", SCAN_ACTION)
                putString("intent_category", Intent.CATEGORY_DEFAULT)
                putString("intent_delivery", "2") // broadcast
            })
        }
        val keystroke = Bundle().apply {
            putString("PLUGIN_NAME", "KEYSTROKE")
            putString("RESET_CONFIG", "true")
            putBundle("PARAM_LIST", Bundle().apply { putString("keystroke_output_enabled", "false") })
        }
        val profile = Bundle().apply {
            putString("PROFILE_NAME", "Stowmesh")
            putString("PROFILE_ENABLED", "true")
            putString("CONFIG_MODE", "CREATE_IF_NOT_EXIST")
            putParcelableArray("APP_LIST", arrayOf(app))
            putParcelableArrayList("PLUGIN_CONFIG", arrayListOf(barcode, intentOut, keystroke))
        }
        sendBroadcast(Intent("$DW.ACTION").apply {
            putExtra("$DW.SET_CONFIG", profile)
            putExtra("SEND_RESULT", "LAST_RESULT")
            putExtra("COMMAND_IDENTIFIER", PROFILE_COMMAND)
        })
    }

    companion object {
        const val DW = "com.symbol.datawedge.api"
        const val PROFILE_COMMAND = "stowmesh-profile"
        const val CHANNEL = "org.stowmesh.scanner/scan"
        const val DEVICE_CHANNEL = "org.stowmesh.scanner/device"
        const val SCAN_ACTION = "org.stowmesh.scanner.SCAN"
    }
}
