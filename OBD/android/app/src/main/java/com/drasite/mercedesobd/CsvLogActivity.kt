package com.drasite.mercedesobd

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.io.File

/** Read-only viewer for private logs and user-granted CSV documents. */
class CsvLogActivity : Activity() {
    private var loader: Thread? = null
    private var graph: CsvTraceView? = null
    private lateinit var body: LinearLayout
    private lateinit var status: TextView
    private lateinit var zoomIn: Button
    private lateinit var zoomOut: Button
    private lateinit var reset: Button

    @Suppress("DEPRECATION")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (getSharedPreferences("settings", MODE_PRIVATE).getBoolean("fullscreen", true)) {
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(0xFF0B1725.toInt())
            fitsSystemWindows = true
        }
        val toolbar = LinearLayout(this).apply { gravity = Gravity.CENTER_VERTICAL }
        fun button(label: String, description: String, action: () -> Unit) = Button(this).apply {
            text = label; textSize = 14f; contentDescription = description
            setTextColor(0xFF5DE4F2.toInt())
            setBackgroundColor(0xFF14263A.toInt())
            setPadding(0, 0, 0, 0); minimumWidth = 0; minimumHeight = 0
            setOnClickListener { action() }
            toolbar.addView(this, LinearLayout.LayoutParams(dp(44), dp(36)))
        }
        button("‹", tr("Volver", "Back")) { finish() }
        val filename = intent.getStringExtra("log_name").orEmpty()
        val title = TextView(this).apply {
            text = filename.ifEmpty { "CSV" }; textSize = 12f; setTextColor(0xFFE6EDF5.toInt())
            maxLines = 1; ellipsize = TextUtils.TruncateAt.MIDDLE
            setPadding(dp(8), 0, dp(8), 0)
        }
        toolbar.addView(title, LinearLayout.LayoutParams(0, -2, 1f))
        zoomOut = button("−", tr("Alejar", "Zoom out")) { graph?.zoom(.5) }
        zoomIn = button("+", tr("Ampliar", "Zoom in")) { graph?.zoom(2.0) }
        reset = button("↔", tr("Ver todo", "Show all")) { graph?.reset() }
        listOf(zoomIn, zoomOut, reset).forEach { it.isEnabled = false }
        root.addView(toolbar)
        body = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(body, LinearLayout.LayoutParams(-1, 0, 1f))
        status = TextView(this).apply {
            text = tr("Cargando CSV…", "Loading CSV…"); textSize = 11f
            gravity = Gravity.CENTER
            setTextColor(0xFFB5C4D7.toInt()); setPadding(dp(8), dp(2), dp(8), dp(2))
        }
        body.addView(status, LinearLayout.LayoutParams(-1, -1))
        setContentView(root)
        loader = Thread({
            val result = runCatching {
                val external = when (intent.action) {
                    Intent.ACTION_VIEW -> requireNotNull(intent.data) { tr("Falta el archivo CSV", "Missing CSV file") }
                    Intent.ACTION_SEND -> requireNotNull(intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)) {
                        tr("Falta el archivo CSV compartido", "Missing shared CSV file")
                    }
                    else -> null
                }
                if (external != null) {
                    require(external.scheme == "content" || external.scheme == "file") {
                        tr("Origen de archivo no compatible", "Unsupported file source")
                    }
                    if (external.scheme == "file") {
                        val file = File(requireNotNull(external.path)).canonicalFile
                        require(!file.toPath().startsWith(File(applicationInfo.dataDir).canonicalFile.toPath())) {
                            tr("El archivo externo no es accesible", "External file is not accessible")
                        }
                    }
                    val name = runCatching {
                        contentResolver.query(external, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                            val index = it.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                            if (it.moveToFirst() && index >= 0) it.getString(index) else null
                        }
                    }.getOrNull() ?: external.lastPathSegment ?: "CSV"
                    val trace = requireNotNull(contentResolver.openInputStream(external)) {
                        tr("No se pudo acceder al CSV", "Could not access CSV")
                    }.use { CsvTrace.readStream(it) }
                    name to trace
                } else {
                    val directory = File(filesDir, "logs").canonicalFile
                    val file = File(directory, filename).canonicalFile
                    require(file.parentFile == directory && file.name == filename && file.extension.equals("csv", true)) {
                        tr("Selecciona un archivo CSV de registros", "Select a CSV log file")
                    }
                    filename to file.inputStream().use { CsvTrace.readStream(it) }
                }
            }
            if (!Thread.currentThread().isInterrupted) runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                result.fold(onSuccess = { (name, trace) ->
                    title.text = name
                    val view = CsvTraceView(this, trace)
                    if (savedInstanceState != null) {
                        view.viewport.zoom(view.viewport.fullSpan / savedInstanceState.getDouble("span", view.viewport.fullSpan))
                        view.viewport.pan(savedInstanceState.getDouble("center", trace.duration / 2) - view.viewport.center)
                    }
                    graph = view
                    body.removeAllViews()
                    body.addView(view, LinearLayout.LayoutParams(-1, -1))
                    listOf(zoomIn, zoomOut, reset).forEach { it.isEnabled = true }
                    if (trace.skipped > 0) Toast.makeText(this,
                        tr("${trace.skipped} filas omitidas", "${trace.skipped} rows skipped"), Toast.LENGTH_LONG).show()
                }, onFailure = {
                    status.text = tr("No se pudo abrir el CSV: ", "Could not open CSV: ") + (it.message ?: it.toString())
                })
            }
        }, "csv-log-reader").apply { start() }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        graph?.viewport?.let { outState.putDouble("span", it.span); outState.putDouble("center", it.center) }
        super.onSaveInstanceState(outState)
    }
    override fun onDestroy() { loader?.interrupt(); super.onDestroy() }
    private fun dp(value: Int) = (value * resources.displayMetrics.density + .5f).toInt()
}
