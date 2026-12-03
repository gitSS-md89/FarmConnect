import React, { useState } from 'react';
import { View, Text, TextInput, Pressable, ScrollView, KeyboardAvoidingView, Platform, ActivityIndicator } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useRouter } from 'expo-router';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useTheme } from '@/src/theme/ThemeContext';
import { useAuth } from '@/src/auth/AuthContext';
import { api } from '@/src/lib/api';
import { PrimaryButton } from '@/src/ui/components';

export default function ForgotPassword() {
  const { colors } = useTheme();
  const { setSession } = useAuth();
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const [step, setStep] = useState<'email' | 'code'>('email');
  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const input = {
    backgroundColor: colors.surfaceSecondary, borderColor: colors.border, borderWidth: 1, borderRadius: 12,
    paddingHorizontal: 14, paddingVertical: 12, fontSize: 15, color: colors.onSurface, marginTop: 12,
  } as const;

  const sendCode = async () => {
    setError(null);
    if (!email.trim()) { setError('Enter your email'); return; }
    setBusy(true);
    try {
      const r = await api('/auth/password/forgot', { method: 'POST', body: JSON.stringify({ email: email.trim() }) });
      setInfo(r.message);
      setStep('code');
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  };

  const reset = async () => {
    setError(null);
    if (code.trim().length !== 6) { setError('Enter the 6-digit code from the email'); return; }
    if (password.length < 8) { setError('New password must be at least 8 characters'); return; }
    setBusy(true);
    try {
      const r = await api('/auth/password/reset', {
        method: 'POST', body: JSON.stringify({ email: email.trim(), code: code.trim(), new_password: password }),
      });
      await setSession(r.token, r.user);
      router.replace('/(tabs)');
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  };

  return (
    <View style={{ flex: 1, backgroundColor: colors.surface }}>
      <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined} style={{ flex: 1 }}>
        <ScrollView contentContainerStyle={{ padding: 24, paddingTop: insets.top + 16 }} keyboardShouldPersistTaps="handled">
          <Pressable testID="forgot-back" onPress={() => router.back()} style={{ width: 40, height: 40, justifyContent: 'center' }}>
            <Ionicons name="arrow-back" size={22} color={colors.onSurface} />
          </Pressable>
          <Text style={{ fontSize: 26, fontWeight: '800', color: colors.onSurface, marginTop: 8 }}>Reset password</Text>
          <Text style={{ color: colors.muted, marginTop: 6 }}>
            {step === 'email'
              ? "Enter your account email and we'll send you a 6-digit code."
              : info || 'Check your email for the code.'}
          </Text>

          {step === 'email' ? (
            <>
              <TextInput testID="forgot-email" style={input} value={email} onChangeText={setEmail} placeholder="you@example.com"
                placeholderTextColor={colors.muted} autoCapitalize="none" keyboardType="email-address" autoComplete="email" />
              {error && <Text style={{ color: colors.error, marginTop: 10 }}>{error}</Text>}
              <View style={{ marginTop: 20 }}>
                {busy ? <ActivityIndicator color={colors.brand} /> : <PrimaryButton testID="forgot-send" label="Send code" onPress={sendCode} />}
              </View>
            </>
          ) : (
            <>
              <TextInput testID="forgot-code" style={input} value={code} onChangeText={setCode} placeholder="6-digit code"
                placeholderTextColor={colors.muted} keyboardType="number-pad" maxLength={6} autoComplete="one-time-code" />
              <TextInput testID="forgot-new-password" style={input} value={password} onChangeText={setPassword}
                placeholder="New password (8+ characters)" placeholderTextColor={colors.muted} secureTextEntry autoComplete="new-password" />
              {error && <Text style={{ color: colors.error, marginTop: 10 }}>{error}</Text>}
              <View style={{ marginTop: 20 }}>
                {busy ? <ActivityIndicator color={colors.brand} /> : <PrimaryButton testID="forgot-reset" label="Set new password" onPress={reset} />}
              </View>
              <Pressable onPress={sendCode} disabled={busy} style={{ alignSelf: 'center', marginTop: 16 }}>
                <Text style={{ color: colors.brandPrimary, fontWeight: '600' }}>Send a new code</Text>
              </Pressable>
            </>
          )}
        </ScrollView>
      </KeyboardAvoidingView>
    </View>
  );
}
