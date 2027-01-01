# frozen_string_literal: true
require 'minitest/autorun'
gem 'openai', ENV['OPENAI_VERSION'] if ENV['OPENAI_VERSION'] && ENV['OPENAI_VERSION'] != 'latest'
require 'openai'

class GemspecTest < Minitest::Test
  def test_gem_can_be_installed_next_to_the_sdk_under_test
    gemspec = Gem::Specification.load(File.expand_path('../traceai-openai.gemspec', __dir__))
    dependency = gemspec.dependencies.find { |candidate| candidate.name == 'openai' }

    assert dependency.requirement.satisfied_by?(Gem::Version.new(::OpenAI::VERSION)),
           "gemspec allows openai #{dependency.requirement}, the SDK under test is #{::OpenAI::VERSION}"
  end
end
