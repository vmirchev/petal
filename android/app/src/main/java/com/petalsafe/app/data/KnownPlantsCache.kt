package com.petalsafe.app.data

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

internal data class KnownPlants(val versionName: String?, val classes: List<String>) {
    companion object {
        fun fromJson(json: JSONObject): KnownPlants {
            val versionName = json.get("version_name") as String
            require(versionName.isNotBlank())
            val classes = readClasses(json.getJSONArray("classes"))
            require(classes.isNotEmpty())
            return KnownPlants(versionName, classes)
        }

        fun readClasses(array: JSONArray): List<String> =
            List(array.length()) { index ->
                (array.get(index) as String).also { require(it.isNotBlank()) }
            }
    }
}

internal class KnownPlantsCache(private val context: Context) {
    private val preferences = context.getSharedPreferences("known_plants", Context.MODE_PRIVATE)

    fun load(): KnownPlants {
        val saved = runCatching {
            preferences.getString(ApiConfig.BASE_URL, null)?.let { KnownPlants.fromJson(JSONObject(it)) }
        }.getOrNull()
        if (saved != null) return saved

        val bundled = runCatching {
            val json = context.assets.open("class_mapping.json").bufferedReader().use { JSONObject(it.readText()) }
            KnownPlants.readClasses(json.getJSONArray("index_to_class"))
        }.getOrDefault(emptyList())
        return KnownPlants(null, bundled)
    }

    fun save(plants: KnownPlants) {
        val json = JSONObject().put("version_name", plants.versionName).put("classes", JSONArray(plants.classes))
        preferences.edit().putString(ApiConfig.BASE_URL, json.toString()).apply()
    }
}
