import { Platform } from 'react-native';
import { getToken } from '@/src/lib/api';

const BASE = process.env.EXPO_PUBLIC_BACKEND_URL;

/** Download sales / investments / produce as CSV: a file download on web, the share sheet on phones. */
export async function exportCsv(kind: 'sales' | 'investments' | 'produce', farmId?: string) {
  const token = await getToken();
  const res = await fetch(`${BASE}/api/export/${kind}.csv${farmId ? `?farm_id=${farmId}` : ''}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) throw new Error(`Export failed (HTTP ${res.status})`);
  const text = await res.text();
  const name = `farmhand-${kind}-${new Date().toISOString().slice(0, 10)}.csv`;

  if (Platform.OS === 'web') {
    const url = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
    const a = document.createElement('a');
    a.href = url; a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return;
  }
  const { File, Paths } = await import('expo-file-system');
  const Sharing = await import('expo-sharing');
  const file = new File(Paths.cache, name);
  if (file.exists) file.delete();
  file.create();
  file.write(text);
  if (await Sharing.isAvailableAsync()) {
    await Sharing.shareAsync(file.uri, { mimeType: 'text/csv', dialogTitle: 'Export', UTI: 'public.comma-separated-values-text' });
  } else {
    throw new Error('Sharing is not available on this device');
  }
}
