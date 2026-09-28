import React, { useEffect } from 'react';
import { Pressable, Text, Platform, StyleSheet } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import * as WebBrowser from 'expo-web-browser';
import * as Google from 'expo-auth-session/providers/google';

WebBrowser.maybeCompleteAuthSession();

// OAuth client IDs from Google Cloud Console (Credentials → OAuth client ID).
const WEB_ID = process.env.EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID;
const IOS_ID = process.env.EXPO_PUBLIC_GOOGLE_IOS_CLIENT_ID;
const ANDROID_ID = process.env.EXPO_PUBLIC_GOOGLE_ANDROID_CLIENT_ID;

/** True when a client ID exists for the platform we are running on. */
export const googleSignInAvailable =
  Platform.OS === 'web' ? !!WEB_ID : Platform.OS === 'ios' ? !!IOS_ID : Platform.OS === 'android' ? !!ANDROID_ID : false;

type Props = {
  colors: any;
  disabled?: boolean;
  onIdToken: (idToken: string) => Promise<void>;
  onError: (msg: string) => void;
};

/** Only render when googleSignInAvailable is true: the hook throws without a client ID. */
export function GoogleSignInButton({ colors, disabled, onIdToken, onError }: Props) {
  const [request, response, promptAsync] = Google.useIdTokenAuthRequest({
    webClientId: WEB_ID,
    iosClientId: IOS_ID,
    androidClientId: ANDROID_ID,
    selectAccount: true,
  });

  useEffect(() => {
    if (!response) return;
    if (response.type === 'success') {
      const idToken = response.params?.id_token || (response as any).authentication?.idToken;
      if (idToken) onIdToken(idToken).catch((e) => onError(e?.message || 'Google sign-in failed'));
      else onError('Google did not return a sign-in token');
    } else if (response.type === 'error') {
      onError(response.error?.message || 'Google sign-in failed');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [response]);

  return (
    <Pressable
      testID="google-login-button"
      onPress={() => promptAsync()}
      disabled={disabled || !request}
      style={[styles.googleBtn, { backgroundColor: colors.surfaceSecondary, borderColor: colors.border, opacity: request ? 1 : 0.6 }]}
    >
      <Ionicons name="logo-google" size={18} color={colors.onSurface} />
      <Text style={{ color: colors.onSurface, fontWeight: '600', marginLeft: 10 }}>Continue with Google</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  googleBtn: { flexDirection: 'row', alignItems: 'center', justifyContent: 'center', paddingVertical: 14, borderRadius: 12, borderWidth: 1 },
});
