package com.servo2040.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Parsed tools/servo2040_body_tests.json, with Python's all-or-nothing validation. */
final class BodyLibrary {
    static final class Motion {
        final String id;
        final String label;
        final JsonObject info;
        final int[][] frames;
        final boolean locomotion;

        Motion(String id, String label, JsonObject info, int[][] frames, boolean locomotion) {
            this.id = id;
            this.label = label;
            this.info = info;
            this.frames = frames;
            this.locomotion = locomotion;
        }
    }

    static final class DriveProfile {
        final String id;
        final String label;
        final String description;
        final double cadence;
        final int[] home;
        final List<int[][]> cycles;

        DriveProfile(String id, String label, String description, double cadence,
                     int[] home, List<int[][]> cycles) {
            this.id = id;
            this.label = label;
            this.description = description;
            this.cadence = cadence;
            this.home = home;
            this.cycles = cycles;
        }
    }

    final List<String> labels;
    final int[] indices;
    final int scale;
    final LinkedHashMap<String, Motion> motions;
    final LinkedHashMap<String, DriveProfile> drives;

    private BodyLibrary(List<String> labels, int[] indices, int scale,
                        LinkedHashMap<String, Motion> motions,
                        LinkedHashMap<String, DriveProfile> drives) {
        this.labels = labels;
        this.indices = indices;
        this.scale = scale;
        this.motions = motions;
        this.drives = drives;
    }

    static BodyLibrary empty() {
        return new BodyLibrary(Collections.<String>emptyList(), new int[0], 1,
                new LinkedHashMap<String, Motion>(), new LinkedHashMap<String, DriveProfile>());
    }

    static BodyLibrary parse(JsonObject library, Map<String, Integer> jointIndices) {
        if (library == null) {
            return empty();
        }
        try {
            JsonElement labelsElement = library.get("joints");
            JsonElement testsElement = library.get("tests");
            if (labelsElement == null || !labelsElement.isJsonArray()
                    || testsElement == null || !testsElement.isJsonArray()) {
                return empty();
            }
            JsonArray labelArray = labelsElement.getAsJsonArray();
            if (labelArray.size() != ServoProtocol.CHANNEL_COUNT) {
                return empty();
            }
            List<String> labels = new ArrayList<>();
            int[] indices = new int[ServoProtocol.CHANNEL_COUNT];
            for (int i = 0; i < labelArray.size(); i++) {
                String label = JsonSupport.strictString(labelArray.get(i));
                if (label == null) {
                    return empty();
                }
                Integer index = jointIndices.get(label);
                if (index == null) {
                    return empty();
                }
                labels.add(label);
                indices[i] = index;
            }
            int[] sorted = indices.clone();
            Arrays.sort(sorted);
            for (int i = 0; i < sorted.length; i++) {
                if (sorted[i] != i) {
                    return empty();
                }
            }

            Integer scaleValue = JsonSupport.exactInt(library.get("scale"));
            if (scaleValue == null || scaleValue <= 0) {
                return empty();
            }
            int scale = scaleValue;

            LinkedHashMap<String, Motion> motions = new LinkedHashMap<>();
            JsonArray tests = testsElement.getAsJsonArray();
            for (JsonElement testElement : tests) {
                JsonObject test = JsonSupport.asObject(testElement);
                if (test == null) {
                    return empty();
                }
                String id = JsonSupport.strictString(test.get("id"));
                String group = JsonSupport.strictString(test.get("group"));
                String label = JsonSupport.strictString(test.get("label"));
                String description = JsonSupport.strictString(test.get("description"));
                if (id == null || id.isEmpty() || group == null || group.isEmpty()
                        || label == null || label.isEmpty()
                        || description == null || description.isEmpty()
                        || motions.containsKey(id)) {
                    return empty();
                }
                int[][] frames = parseFrames(test.get("frames"), scale);
                if (frames == null || !Arrays.equals(frames[0], frames[frames.length - 1])) {
                    return empty();
                }
                JsonObject info = new JsonObject();
                JsonElement walking = test.get("locomotion");
                if (walking != null && (!walking.isJsonPrimitive() || !walking.getAsJsonPrimitive().isBoolean())) {
                    return empty();
                }
                boolean locomotion = walking != null && walking.getAsBoolean();
                info.addProperty("id", id);
                info.addProperty("group", group);
                info.addProperty("label", label);
                info.addProperty("description", description);
                info.addProperty("locomotion", locomotion);
                motions.put(id, new Motion(id, label, info, frames, locomotion));
            }

            LinkedHashMap<String, DriveProfile> drives = new LinkedHashMap<>();
            try {
                JsonElement driveElement = library.get("drive");
                if (driveElement == null || !driveElement.isJsonArray()) {
                    throw new IllegalArgumentException("drive is not an array");
                }
                for (JsonElement profileElement : driveElement.getAsJsonArray()) {
                    JsonObject drive = JsonSupport.asObject(profileElement);
                    if (drive == null) {
                        throw new IllegalArgumentException("drive profile is not an object");
                    }
                    String mode = JsonSupport.strictString(drive.get("id"));
                    String label = JsonSupport.strictString(drive.get("label"));
                    String description = JsonSupport.strictString(drive.get("description"));
                    Double cadence = JsonSupport.strictNumber(drive.get("cadence"));
                    if (mode == null || mode.isEmpty() || label == null || label.isEmpty()
                            || description == null || description.isEmpty()
                            || drives.containsKey(mode)
                            || cadence == null || cadence < 0.25 || cadence > 2.0) {
                        throw new IllegalArgumentException("invalid drive profile metadata");
                    }
                    int[][] homeFrames = parseFrames(drive.get("home"), scale);
                    if (homeFrames == null || homeFrames.length != 1) {
                        throw new IllegalArgumentException("invalid drive home");
                    }
                    List<int[][]> translation = parseCycles(drive.get("translation"), scale);
                    if (translation == null || translation.size() != 8) {
                        throw new IllegalArgumentException("invalid drive translation");
                    }
                    int[][] left = parseFrames(drive.get("left"), scale);
                    int[][] right = parseFrames(drive.get("right"), scale);
                    if (left == null || right == null) {
                        throw new IllegalArgumentException("invalid drive turn cycle");
                    }
                    List<int[][]> cycles = new ArrayList<>(translation);
                    cycles.add(left);
                    cycles.add(right);
                    int count = cycles.get(0).length;
                    if (count < 2) {
                        throw new IllegalArgumentException("drive cycle too short");
                    }
                    for (int[][] cycle : cycles) {
                        if (cycle.length != count) {
                            throw new IllegalArgumentException("drive cycles differ in length");
                        }
                    }
                    drives.put(mode, new DriveProfile(mode, label, description,
                            cadence, homeFrames[0], cycles));
                }
            } catch (RuntimeException ignored) {
                // Python catches KeyError/TypeError/ValueError around the profile
                // loop and leaves the whole drive library empty while keeping motions.
                drives.clear();
            }

            return new BodyLibrary(labels, indices, scale, motions, drives);
        } catch (RuntimeException error) {
            return empty();
        }
    }

    private static List<int[][]> parseCycles(JsonElement cyclesElement, int scale) {
        if (cyclesElement == null || !cyclesElement.isJsonArray()) {
            return null;
        }
        JsonArray cyclesArray = cyclesElement.getAsJsonArray();
        List<int[][]> cycles = new ArrayList<>(cyclesArray.size());
        for (JsonElement cycleElement : cyclesArray) {
            int[][] cycle = parseFrames(cycleElement, scale);
            if (cycle == null) {
                return null;
            }
            cycles.add(cycle);
        }
        return cycles;
    }

    private static int[][] parseFrames(JsonElement framesElement, int scale) {
        if (framesElement == null || !framesElement.isJsonArray()) {
            return null;
        }
        JsonArray framesArray = framesElement.getAsJsonArray();
        if (framesArray.size() == 0) {
            return null;
        }
        int[][] frames = new int[framesArray.size()][];
        for (int i = 0; i < framesArray.size(); i++) {
            JsonElement frameElement = framesArray.get(i);
            if (frameElement == null || !frameElement.isJsonArray()) {
                return null;
            }
            JsonArray frameArray = frameElement.getAsJsonArray();
            if (frameArray.size() != ServoProtocol.CHANNEL_COUNT) {
                return null;
            }
            int[] frame = new int[ServoProtocol.CHANNEL_COUNT];
            for (int j = 0; j < frameArray.size(); j++) {
                Integer value = JsonSupport.exactInt(frameArray.get(j));
                if (value == null || Math.abs((long) value) >= scale) {
                    return null;
                }
                frame[j] = value;
            }
            frames[i] = frame;
        }
        return frames;
    }
}
