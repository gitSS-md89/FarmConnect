import * as ImagePicker from 'expo-image-picker';
import { ImageManipulator, SaveFormat } from 'expo-image-manipulator';

export type PickedImage = { base64: string; dataUrl: string; uri: string };

/**
 * Let the user take or choose a photo, then shrink it so uploads stay small on slow
 * rural connections and under the server's 1.8 MB limit.
 */
export async function pickImage(opts: {
  source?: 'library' | 'camera';
  aspect?: [number, number];
  maxSize?: number;       // longest edge in px
  quality?: number;       // JPEG quality 0–1
} = {}): Promise<PickedImage | { error: string } | null> {
  const { source = 'library', aspect, maxSize = 1280, quality = 0.7 } = opts;
  const perm = source === 'camera'
    ? await ImagePicker.requestCameraPermissionsAsync()
    : await ImagePicker.requestMediaLibraryPermissionsAsync();
  if (!perm.granted) return { error: source === 'camera' ? 'Camera permission needed' : 'Photo library permission needed' };

  const pickerOpts: ImagePicker.ImagePickerOptions = {
    mediaTypes: ['images'], quality: 1, allowsEditing: !!aspect, aspect,
  };
  const r = source === 'camera'
    ? await ImagePicker.launchCameraAsync(pickerOpts)
    : await ImagePicker.launchImageLibraryAsync(pickerOpts);
  if (r.canceled || !r.assets?.[0]) return null;
  const a = r.assets[0];

  const ctx = ImageManipulator.manipulate(a.uri);
  if ((a.width || 0) >= (a.height || 0)) {
    if ((a.width || 0) > maxSize) ctx.resize({ width: maxSize });
  } else if ((a.height || 0) > maxSize) {
    ctx.resize({ height: maxSize });
  }
  const img = await ctx.renderAsync();
  const out = await img.saveAsync({ format: SaveFormat.JPEG, compress: quality, base64: true });
  if (!out.base64) return { error: 'Could not read the image' };
  return { base64: out.base64, dataUrl: `data:image/jpeg;base64,${out.base64}`, uri: out.uri };
}
