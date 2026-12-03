import React, { useCallback, useEffect, useState } from 'react';
import { View, Text, TextInput, Pressable, ActivityIndicator, Alert, Platform } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useRouter } from 'expo-router';
import { useTheme } from '@/src/theme/ThemeContext';
import { useAuth } from '@/src/auth/AuthContext';
import { api } from '@/src/lib/api';
import { Card, PrimaryButton } from '@/src/ui/components';
import { exportCsv } from '@/src/lib/exportCsv';

type Panel = null | 'password' | 'blocked' | 'delete' | 'export';

/** Settings → Account: change password, blocked users, legal links, delete account. */
export function AccountSection() {
  const { colors } = useTheme();
  const { user, setSession, clearSession } = useAuth();
  const router = useRouter();
  const [open, setOpen] = useState<Panel>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; ok: boolean } | null>(null);
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirmText, setConfirmText] = useState('');
  const [deletePw, setDeletePw] = useState('');
  const [blocked, setBlocked] = useState<{ user_id: string; name: string }[]>([]);
  const hasPassword = user?.provider !== 'google';

  const input = {
    backgroundColor: colors.surface, borderColor: colors.border, borderWidth: 1, borderRadius: 12,
    paddingHorizontal: 14, paddingVertical: 11, fontSize: 15, color: colors.onSurface, marginTop: 10,
  } as const;

  const toggle = (p: Panel) => { setMsg(null); setOpen(open === p ? null : p); };

  const loadBlocked = useCallback(async () => {
    try { setBlocked(await api('/community/blocked')); } catch {}
  }, []);
  useEffect(() => { if (open === 'blocked') loadBlocked(); }, [open, loadBlocked]);

  const changePassword = async () => {
    if (next.length < 8) { setMsg({ text: 'New password must be at least 8 characters', ok: false }); return; }
    setBusy(true); setMsg(null);
    try {
      const r = await api('/auth/password/change', { method: 'POST', body: JSON.stringify({ current_password: current, new_password: next }) });
      await setSession(r.token, r.user);
      setCurrent(''); setNext('');
      setMsg({ text: 'Password changed. Other devices have been signed out.', ok: true });
    } catch (e: any) { setMsg({ text: e.message, ok: false }); }
    finally { setBusy(false); }
  };

  const unblock = async (id: string) => {
    try { await api(`/community/users/${id}/block`, { method: 'DELETE' }); await loadBlocked(); } catch {}
  };

  const doDelete = async () => {
    setBusy(true); setMsg(null);
    try {
      await api('/users/me', { method: 'DELETE', body: JSON.stringify({ confirm: confirmText.trim(), password: hasPassword ? deletePw : undefined }) });
      await clearSession();
      router.replace('/auth');
    } catch (e: any) { setMsg({ text: e.message, ok: false }); }
    finally { setBusy(false); }
  };

  const confirmDelete = () => {
    const go = () => { doDelete(); };
    if (Platform.OS === 'web') {
      if (typeof window !== 'undefined' && window.confirm('Delete your account and all farm data permanently?')) go();
      return;
    }
    Alert.alert('Delete account?', 'Your farms, records, chats and posts will be permanently deleted. This cannot be undone.', [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Delete', style: 'destructive', onPress: go },
    ]);
  };

  const Row = ({ icon, label, onPress, danger, testID }: any) => (
    <Pressable testID={testID} onPress={onPress} style={{ flexDirection: 'row', alignItems: 'center', paddingVertical: 12 }}>
      <Ionicons name={icon} size={18} color={danger ? colors.error : colors.onSurface} />
      <Text style={{ flex: 1, marginLeft: 12, color: danger ? colors.error : colors.onSurface, fontWeight: '600' }}>{label}</Text>
      <Ionicons name="chevron-forward" size={16} color={colors.muted} />
    </Pressable>
  );

  const Message = () => msg ? <Text style={{ color: msg.ok ? colors.brand : colors.error, marginTop: 10 }}>{msg.text}</Text> : null;

  return (
    <Card style={{ marginTop: 16 }} testID="account-settings-card">
      <Text style={{ color: colors.muted, fontWeight: '600', fontSize: 12, marginBottom: 4 }}>ACCOUNT & PRIVACY</Text>

      {hasPassword && <Row testID="open-change-password" icon="key-outline" label="Change password" onPress={() => toggle('password')} />}
      {open === 'password' && (
        <View style={{ paddingBottom: 12 }}>
          <TextInput testID="current-password" style={input} value={current} onChangeText={setCurrent} placeholder="Current password"
            placeholderTextColor={colors.muted} secureTextEntry autoComplete="password" />
          <TextInput testID="new-password" style={input} value={next} onChangeText={setNext} placeholder="New password (8+ characters)"
            placeholderTextColor={colors.muted} secureTextEntry autoComplete="new-password" />
          <Message />
          <View style={{ marginTop: 12 }}>
            {busy ? <ActivityIndicator color={colors.brand} /> : <PrimaryButton testID="save-password" label="Update password" onPress={changePassword} />}
          </View>
        </View>
      )}

      <Row testID="open-blocked" icon="person-remove-outline" label="Blocked users" onPress={() => toggle('blocked')} />
      {open === 'blocked' && (
        <View style={{ paddingBottom: 12 }}>
          {blocked.length === 0 ? <Text style={{ color: colors.muted }}>You haven{"'"}t blocked anyone.</Text> :
            blocked.map((b) => (
              <View key={b.user_id} style={{ flexDirection: 'row', alignItems: 'center', paddingVertical: 6 }}>
                <Text style={{ flex: 1, color: colors.onSurface }}>{b.name || 'Farmer'}</Text>
                <Pressable testID={`unblock-${b.user_id}`} onPress={() => unblock(b.user_id)}>
                  <Text style={{ color: colors.brandPrimary, fontWeight: '700' }}>Unblock</Text>
                </Pressable>
              </View>
            ))}
        </View>
      )}

      <Row testID="open-export" icon="download-outline" label="Export my records (CSV)" onPress={() => toggle('export')} />
      {open === 'export' && (
        <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 8, paddingBottom: 12 }}>
          {([['sales', 'Sales'], ['investments', 'Expenses'], ['produce', 'Stock']] as const).map(([k, label]) => (
            <Pressable key={k} testID={`export-${k}`} disabled={busy} onPress={async () => {
              setBusy(true); setMsg(null);
              try { await exportCsv(k); } catch (e: any) { setMsg({ text: e.message, ok: false }); }
              finally { setBusy(false); }
            }} style={{ paddingHorizontal: 14, height: 36, borderRadius: 999, borderWidth: 1, borderColor: colors.border, justifyContent: 'center' }}>
              <Text style={{ color: colors.onSurface, fontWeight: '600' }}>{label}</Text>
            </Pressable>
          ))}
          <Message />
        </View>
      )}

      <Row testID="open-privacy" icon="shield-checkmark-outline" label="Privacy Policy" onPress={() => router.push('/legal/privacy')} />
      <Row testID="open-terms" icon="document-text-outline" label="Terms of Use" onPress={() => router.push('/legal/terms')} />

      <Row testID="open-delete-account" icon="trash-outline" label="Delete account" danger onPress={() => toggle('delete')} />
      {open === 'delete' && (
        <View style={{ paddingBottom: 4 }}>
          <Text style={{ color: colors.onSurface, lineHeight: 20 }}>
            This permanently deletes your account, farms, produce, sales, expenses, AI chats, community posts and photos.
          </Text>
          {hasPassword && (
            <TextInput testID="delete-password" style={input} value={deletePw} onChangeText={setDeletePw} placeholder="Your password"
              placeholderTextColor={colors.muted} secureTextEntry />
          )}
          <TextInput testID="delete-confirm" style={input} value={confirmText} onChangeText={setConfirmText}
            placeholder='Type DELETE to confirm' placeholderTextColor={colors.muted} autoCapitalize="characters" />
          <Message />
          <Pressable
            testID="confirm-delete-account"
            disabled={busy || confirmText.trim() !== 'DELETE'}
            onPress={confirmDelete}
            style={{ marginTop: 12, paddingVertical: 14, borderRadius: 12, alignItems: 'center', backgroundColor: colors.error,
              opacity: busy || confirmText.trim() !== 'DELETE' ? 0.5 : 1 }}
          >
            {busy ? <ActivityIndicator color="#fff" /> : <Text style={{ color: '#fff', fontWeight: '700' }}>Delete my account</Text>}
          </Pressable>
        </View>
      )}
    </Card>
  );
}
