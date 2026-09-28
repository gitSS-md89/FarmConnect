import React from 'react';
import { View, Text, ScrollView, Pressable } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { useTheme } from '@/src/theme/ThemeContext';
import { ScreenHeader } from '@/src/ui/components';
import { PRIVACY, TERMS, LEGAL_UPDATED } from '@/src/legal/content';

export default function LegalDoc() {
  const { colors } = useTheme();
  const router = useRouter();
  const { doc } = useLocalSearchParams<{ doc: string }>();
  const isTerms = doc === 'terms';
  const sections = isTerms ? TERMS : PRIVACY;

  return (
    <View style={{ flex: 1, backgroundColor: colors.surface }}>
      <ScreenHeader
        testID="legal-header"
        title={isTerms ? 'Terms of Use' : 'Privacy Policy'}
        subtitle={`Last updated ${LEGAL_UPDATED}`}
        right={router.canGoBack() ? (
          <Pressable onPress={() => router.back()} style={{ width: 40, height: 40, borderRadius: 20, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.surfaceTertiary }}>
            <Ionicons name="arrow-back" size={18} color={colors.onSurface} />
          </Pressable>
        ) : null}
      />
      <ScrollView contentContainerStyle={{ padding: 20, paddingBottom: 48, maxWidth: 760, width: '100%', alignSelf: 'center' }}>
        {sections.map((s) => (
          <View key={s.heading} style={{ marginBottom: 20 }}>
            <Text style={{ color: colors.onSurface, fontSize: 17, fontWeight: '700', marginBottom: 6 }}>{s.heading}</Text>
            {s.body.map((p, i) => (
              <Text key={i} style={{ color: colors.onSurface, lineHeight: 22, marginBottom: 8 }}>{p}</Text>
            ))}
          </View>
        ))}
      </ScrollView>
    </View>
  );
}
